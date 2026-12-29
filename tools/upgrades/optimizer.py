"""Run the Optimizer's materials searches and retain the boards it actually served."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import ondemand as od
import rating_mode

from hbuilder.domain.team import Team
from upgrades import detail


@dataclass
class Answer:
    rows: list
    deal: dict
    focus: str
    board: Any


def _answer(eng: Any, obj: dict, rows: list, board: Any = None) -> Answer:
    """Read the exact winning plan while the account and its judge are still installed."""
    if not rows:
        raise ValueError(f"No planned teams for {obj['key']}")
    lead, members, value = rows[0]
    team = Team(leader=eng.by_id[lead], members=tuple(eng.by_id[c] for c in members))
    if obj["song"]:
        deal = detail.song_deal(eng, obj, team, value, planned=True)
        order = [c.id for c in eng.reps if c.id in members]
        held = eng.served_plan(eng.index[obj["song"]], lead, order, eng.assumptions, obj["objective"])
        if held is None:
            raise ValueError("the Optimizer's board is no longer available")
        board = held[:2]
    else:
        deal = {**board["bench_slots"], **detail.slots(board["team"])}
    return Answer(rows, deal, detail.focus(team, eng.pool.ctx.cfg.run_state), board)


def _rows(payload: dict, objective: str) -> list:
    field = "song_max" if objective == "max" else "best"
    return [[r["leader"], sorted(r["members"]), float(r[field])] for r in payload["ranking"]]


def search(eng: Any, obj: dict, cancel: threading.Event) -> Answer:
    eng.acquire()
    try:
        payload = eng.search(
            obj["song"] or None,
            od.Filters(),
            objective=obj["objective"],
            assumptions=eng.assumptions,
            clears=eng.clears,
            cancel=cancel,
            # one song by the Max: from the team screen, as the Optimizer's own request (`hbweb.jobs`)
            **({"screened": True} if obj["song"] and obj["objective"] == "max" else {}),
        )
        rows = _rows(payload, obj["objective"])
        board = payload["ranking"][0].get("common_board") if rows else None
        return _answer(eng, obj, rows, board)
    finally:
        eng.release()


class _RatingEngine:
    """Plan the complete shortlist without Rating's preliminary board-score cutoff."""

    def __init__(self, eng: Any) -> None:
        self.engine = eng
        self.rows: dict[str, list] = {}

    def __getattr__(self, attr: str) -> Any:
        return getattr(self.engine, attr)

    def search(self, song: str, filters: Any, **kwargs: Any) -> dict:
        kwargs.pop("need", None)
        kwargs["top"] = od.RANKING
        payload = self.engine.search(song, filters, **kwargs)
        rows = _rows(payload, kwargs["objective"])
        if not filters.leader_card:
            self.rows[song] = rows
        return payload

    def search_many(self, songs: list, filters: Any, **kwargs: Any) -> list:
        kwargs.pop("need", None)
        kwargs["top"] = od.RANKING
        payloads = self.engine.search_many(songs, filters, **kwargs)
        for song, payload in zip(songs, payloads, strict=True):
            self.rows[song] = _rows(payload, kwargs["objective"])
        return payloads


def _unplanned(charts: list[dict], chosen: dict, engine_for: Callable, cancel: threading.Event) -> dict:
    """The winner of each song on the chart the search made no plan for, by song and difficulty: the
    plans of a difficulty are made together, as each one alone leaves most workers idle."""
    left: dict[str, list[str]] = {}
    for c in charts:
        if chosen[c["song"]]["difficulty"] != c["difficulty"]:
            left.setdefault(c["difficulty"], []).append(c["song"])
    prices: dict[tuple[str, str], float | None] = {}
    for diff, songs in left.items():
        eng = engine_for(diff)
        try:
            teams = {m: chosen[m]["rows"][0] for m in songs if not eng.rows.get(m)}
            if not teams:
                continue
            asks = [(m, r["leader"], r["members"]) for m, r in teams.items()]
            a, objective = eng.assumptions, charts[0]["objective"]
            values = eng.planned_values(asks, a, objective, cancel, own_chart=True)
            if values is None:
                values = [eng.served_value(*ask, a, objective, cancel) for ask in asks]
            prices.update({(m, diff): v for m, v in zip(teams, values, strict=True)})
        finally:
            eng.release()
    return prices


def rating(
    charts: list[dict], build: Callable, cancel: threading.Event, chart_ready: Callable | None = None
) -> dict[str, Answer]:
    """The same chart groups, probes and tie rule as Rating's 'A team per song'."""
    first = charts[0]
    engines: dict[str, _RatingEngine] = {}

    def engine_for(diff: str) -> _RatingEngine:
        if diff not in engines:
            engines[diff] = _RatingEngine(build(diff))
        eng = engines[diff]
        eng.acquire()
        return eng

    songs: dict[str, dict] = {}
    for chart in charts:
        song = chart["song"]
        if song in songs:
            songs[song]["contender"] = {"difficulty": chart["difficulty"]}
        else:
            songs[song] = {"music_id": song, "difficulty": chart["difficulty"]}
    objective = first["objective"]
    try:
        eng = engine_for(first["difficulty"])
        eng.release()
        opts = dict(
            filters=od.Filters(leader_member=first["leader_member"]),
            assumptions=eng.assumptions,
            objective=objective,
            songs=list(songs.values()),
            teams=1,
        )

        def progress(event: dict) -> None:
            if chart_ready and event["type"] == "song" and event["song"]["rows"]:
                row = event["song"]
                chart_ready(
                    dict(
                        song=row["music_id"],
                        difficulty=row["difficulty"],
                        points=rating_mode._value(row["rows"][0], objective),
                    )
                )

        result = rating_mode.run_each_song(opts, engine_for=engine_for, emit=progress, cancel=cancel)
        chosen = {s["music_id"]: s for s in result["songs"]}
        prices = _unplanned(charts, chosen, engine_for, cancel)
        answers = {}
        for obj in charts:
            music, diff = obj["song"], obj["difficulty"]
            # the search asks for a chart's engine only when it plans on that chart
            eng = engine_for(diff)
            try:
                rows = eng.rows.get(music, [])
                winner = chosen[music]
                if winner["difficulty"] == diff:
                    # The probe can beat a full search of the other chart.
                    r = winner["rows"][0]
                    head = [r["leader"], sorted(r["members"]), rating_mode._value(r, objective)]
                    rows = [head, *(row for row in rows if row[:2] != head[:2])]
                elif not rows:
                    # A probe below Rating's gate is the only plan on this chart.
                    r = winner["rows"][0]
                    score = prices[music, diff]
                    if score is None:
                        raise ValueError(f"No plan on {obj['key']}")
                    rows = [[r["leader"], sorted(r["members"]), score]]
                answers[obj["key"]] = _answer(eng, obj, rows)
            finally:
                eng.release()
        return answers
    finally:
        for eng in engines.values():
            eng.close()
