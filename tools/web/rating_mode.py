"""The Optimizer's Holomem Rating goal: which songs count for a holomem, where the account
stands (`dumps/holomem_rating.json`, the refresh's `holomem_rating` step), and the two
searches.

- **Each song**: one search per song, the holomem leading (a run is credited to its leader),
  ranked by Max (every ACTIVE fires: the high-score ranking keeps a player's best run) or by
  the expectation. Each song is played at its hardest chart within the player's level.
- **One team**: a single team for the holomem's songs, ranked by the rating it would leave
  (`rating.merged_value`), on one board for every song or a board per song.

The rating rules themselves are `hbuilder.domain.rating`.
"""

from __future__ import annotations

import dataclasses
import datetime
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import chart_check
import plan_cut

from hbuilder import paths
from hbuilder.domain import rating
from hbuilder.domain.song_chart import ChartLibrary, SongChart, SongError
from hbuilder.errors import MissingInput
from hbuilder.game_day import DAY_MS

RATING_PATH = paths.DUMPS / "holomem_rating.json"

# Songs searched whole when the player ticks none (a song's search is 5-30 s): the first by the team
# screen's values hold the three best (`songs_to_search`).
SEARCHED = 5
# A team for several songs is searched on at most this many charts (each team is scored on
# every one of them).
MAX_MERGED_SONGS = 8
# The difficulty the one-team engine is built at: its charts are each song's own, this names
# the leaf it starts from and the judge its board plans are held under (a row's detail
# rebuilds the board on the same leaf, `row_detail.two_stage_detail`'s `shared_board`).
ENGINE_DIFFICULTY = "EXPERT"


def one_board_cast(holomem: str, singer_types: Sequence[str]):
    """The cast ONE board for every song of a holomem's rating is planned for
    (`RefineContext.board_cast`): her, with the songs' singer type when they all share one."""
    from hbuilder.domain.board_plan import SongCast  # noqa: PLC0415

    scopes = {t or "" for t in singer_types}
    return SongCast((holomem,), scopes.pop() if len(scopes) == 1 else "")


def _read_json(path) -> Any:
    import json  # noqa: PLC0415

    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None


def rating_doc() -> dict | None:
    doc = _read_json(RATING_PATH)
    return doc if isinstance(doc, dict) else None


def music_songs() -> dict[str, rating.RatingSong]:
    """Every song of the master as a `RatingSong`, by music id."""
    from hbweb import songs  # noqa: PLC0415

    out = {}
    for d in songs.music_rows():
        music_id = str(d.get("id") or "")
        if not music_id:
            continue
        out[music_id] = rating.RatingSong(
            music_id=music_id,
            singers=tuple(d.get("characterIds") or ()),
            singer_type=str(d.get("musicSingerType") or "").rsplit("_", 1)[-1].lower(),
            rating_target=bool(d.get("isHighestScoreRatingTarget")),
            start_ms=int(d.get("startTime") or 0),
        )
    return out


def chart_table() -> dict[str, dict[str, SongChart]]:
    """`{music: {DIFFICULTY: chart}}` of every chart on disk, from the library the searches score
    with; empty when there is no chart file it can read."""
    import leaf_inputs  # noqa: PLC0415

    try:
        library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD"))  # charts_all.json
    except (MissingInput, SongError):
        return {}
    out: dict[str, dict[str, SongChart]] = {}
    for chart in library.charts.values():
        out.setdefault(chart.music_id, {})[chart.difficulty] = chart
    return out


def holomem_names() -> dict[str, str]:
    from hbweb import config  # noqa: PLC0415

    tree = _read_json(config.SKILLTREE_PATH) or {}
    return {m["chr"]: m["name"] for m in tree.get("members") or [] if m.get("chr") and m.get("name")}


def current_per_song(doc: Mapping | None, chr_id: str) -> dict[str, dict]:
    """`{music: {rating, score, difficulty}}`: the holomem's record on each song, at its best
    difficulty."""
    out: dict[str, dict] = {}
    for music_id, diffs in ((doc or {}).get("records") or {}).get(chr_id, {}).items():
        best = max(
            diffs.items(), key=lambda kv: (kv[1].get("rating", 0), kv[1].get("score", 0)), default=None
        )
        if best:
            out[music_id] = {
                "rating": int(best[1].get("rating") or 0),
                "score": int(best[1].get("score") or 0),
                "difficulty": best[0],
            }
    return out


def next_border(borders: Sequence[Mapping], rank: int | None, rating_now: int) -> dict | None:
    """The next reward border above the account: the best tier it is not in yet (the top
    1000 when it is not ranked), with the rating it takes."""
    better = [b for b in borders if b.get("rank") and (rank is None or int(b["rank"]) < rank)]
    if not better:
        return None
    target = max(better, key=lambda b: int(b["rank"]))
    need = int(target.get("rating") or 0)
    return {"rank": int(target["rank"]), "rating": need, "gap": max(0, need - rating_now)}


def owned_state(doc: Mapping | None) -> Callable[[rating.RatingSong], bool | None]:
    """Whether the account owns a song, as far as the last read tells: True, False, or None when it
    cannot tell. A song out since the day before that read, or after it, may have been given to the
    account later (an event's songs come one by one while it runs), so its absence says nothing."""
    owned = set((doc or {}).get("owned_songs") or ())
    try:
        read_ms = datetime.datetime.fromisoformat(str((doc or {}).get("_captured_at"))).timestamp() * 1000
    except ValueError:
        read_ms = None

    def state(song: rating.RatingSong) -> bool | None:
        if song.music_id in owned:
            return True
        if read_ms is not None and song.start_ms > read_ms - DAY_MS:
            return None
        return False

    return state


def song_pool(
    chr_id: str,
    *,
    max_level: int,
    owned_only: bool = True,
    doc: Mapping | None = None,
    now_ms: int | None = None,
    other_charts: bool = True,
) -> tuple[list[dict], list[dict]]:
    """`(songs, left out)` for `chr_id`'s rating: each counted song at its hardest chart within
    `max_level` (`rating.pick_chart`), best estimated first; left out, each with why. The estimate
    is the best of the charts the search plays: that one and the song's other chart
    (`ChartLibrary.contender`), or that one alone for a run without `other_charts`. `owned_only`
    leaves out the songs the account did not own when it was read; one too new to tell
    (`owned_state` None) is offered, with `owned` None."""
    from hbweb import songs  # noqa: PLC0415

    doc = rating_doc() if doc is None else doc
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    owned = set((doc or {}).get("owned_songs") or ())
    owns = owned_state(doc)
    current = current_per_song(doc, chr_id)
    titles, _singers = songs.song_labels()
    names = holomem_names()
    charts = chart_table()
    library = ChartLibrary({ChartLibrary.key(m, d): c for m, by in charts.items() for d, c in by.items()})
    out: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for music_id, song in music_songs().items():
        if not rating.counts_for(song, chr_id, now_ms):
            continue
        base = {
            "music_id": music_id,
            "title": titles.get(music_id) or music_id,
            "singer_type": song.singer_type,
            "singers": [names.get(c, c) for c in song.singers],
            "owned": owns(song),
            "current": current.get(music_id),
        }
        levels = {d: c.difficulty_level for d, c in charts.get(music_id, {}).items()}
        if not levels:
            skipped.append({**base, "why": "no chart on this PC yet (refresh)"})
            continue
        if owned_only and owned and base["owned"] is False:
            skipped.append({**base, "why": "not owned at your last Refresh"})
            continue
        difficulty = rating.pick_chart(levels, max_level)
        if difficulty is None:
            skipped.append({**base, "why": f"every chart is above level {max_level}"})
            continue
        c = charts[music_id][difficulty]
        other = library.contender(music_id, difficulty, max_level) if other_charts else None
        out.append(
            {
                **base,
                "difficulty": difficulty,
                "level": c.difficulty_level,
                # what the song pays before any team at the better of the charts the search plays,
                # the factor K and the slides' invisible points included: it orders the songs, and
                # a search that names none takes the first ones. `difficulty` stays the hardest
                # chart even when the other one pays more: the search tries that one after it
                "scale": round(max(p.team_free_base() for p in (c, other) if p is not None), 5),
            }
        )
    out.sort(key=lambda s: (-s["scale"], s["music_id"]))
    return out, skipped


def ownership(doc: Mapping | None) -> str:
    """What the records say about the songs the account owns: "known" (a list of them),
    "empty" (an empty list) or "unknown" (no records, or records without the list). Only a
    known list filters the songs ("Only songs you own"); otherwise every song is offered."""
    if not doc or "owned_songs" not in doc:
        return "unknown"
    return "known" if doc.get("owned_songs") else "empty"


def status(chr_id: str, *, max_level: int, owned_only: bool = True) -> dict:
    """Where the account stands on `chr_id`'s ranking, and the songs that count for it."""
    doc = rating_doc()
    current = current_per_song(doc, chr_id)
    per_song = {m: r["rating"] for m, r in current.items()}
    now = rating.holomem_rating(per_song)
    ranking = (doc or {}).get("ranking") or {}
    rank = (ranking.get("ranks") or {}).get(chr_id)
    borders = (ranking.get("borders") or {}).get(chr_id) or []
    pool, skipped = song_pool(chr_id, max_level=max_level, owned_only=owned_only, doc=doc)
    return {
        "holomem": chr_id,
        "name": holomem_names().get(chr_id, chr_id),
        "have_records": doc is not None,
        "captured_at": (doc or {}).get("_captured_at"),
        "rating": now,
        "top": [{"music_id": m, "rating": r} for m, r in rating.top_songs(per_song)],
        "rank": rank,
        "borders": borders,
        "next_border": next_border(borders, rank, now),
        "ranking_read_at": ranking.get("read_at"),
        "ranking_note": (doc or {}).get("ranking_note"),
        "account_total": (doc or {}).get("total"),
        "ownership": ownership(doc),
        "songs": pool,
        "skipped": skipped,
    }


def holomem_list() -> list[dict]:
    """Every holomem some song counts for, with the account's rating and rank on hers."""
    doc = rating_doc() or {}
    ratings = doc.get("ratings") or {}
    ranks = ((doc.get("ranking") or {}).get("ranks")) or {}
    names = holomem_names()
    rated = {c for s in music_songs().values() for c in s.singers if rating.counts_for(s, c)}
    return sorted(
        (
            {"chr": c, "name": names.get(c, c), "rating": int(ratings.get(c) or 0), "rank": ranks.get(c)}
            for c in rated
        ),
        key=lambda r: r["chr"],
    )


# ---------------------------------------------------------------------------- searches
def predicted(current: Mapping[str, Mapping], new: Mapping[str, int]) -> dict:
    """The holomem's rating now and once each song in `new` (music -> rating) is played."""
    per_song = {m: int(r["rating"]) for m, r in current.items()}
    after = rating.rating_with(per_song, new)
    merged = dict(per_song)
    for m, r in new.items():
        if r > merged.get(m, 0):
            merged[m] = r
    return {
        "now": rating.holomem_rating(per_song),
        "after": after,
        "gain": after - rating.holomem_rating(per_song),
        "top": [
            {"music_id": m, "rating": r, "new": r > per_song.get(m, 0)} for m, r in rating.top_songs(merged)
        ],
    }


# A song's other chart (HARD for an EXPERT pick, `ChartLibrary.contender`) is worth telling only
# when its #1 rates higher: a value above the nominal #1's rating border (`_border`; a tie keeps the
# nominal chart). The nominal #1 team is scored there first (the probe), and the full search runs
# only when the probe reaches that border (`_other_earns`).


def _cancelled(cancel) -> None:
    if cancel is not None and cancel.is_set():
        from ondemand import Cancelled  # noqa: PLC0415

        raise Cancelled()


def _search_rows(eng, music_id: str, filters, opts: Mapping, top: int, cancel) -> tuple[dict, list[dict]]:
    """`(payload, rows)`: one search of `music_id` on `eng` (released here), its first `top`
    teams with their rating (by Max or by expected, the run's objective)."""
    objective = opts["objective"]
    try:
        payload = eng.search(
            music_id,
            filters,
            emit=None,
            cancel=cancel,
            top=max(top, 3),
            objective=objective,
            # only the first `top` rows are read: the teams far below them get no plan
            need=max(top, 3),
            **({"assumptions": opts["assumptions"]} if opts.get("assumptions") is not None else {}),
        )
    finally:
        eng.release()
    return payload, _rows_of(payload, top, objective)


def _pinned_row(eng, music_id: str, team: Mapping, opts: Mapping, cancel) -> dict | None:
    """The row of a search pinned to the team of the row `team` (`_search_rows`), or None when the wallet
    funds no plan for it on that chart: it keeps the chart it is served on. Any other failure is raised."""
    import ondemand  # noqa: PLC0415

    pin = dataclasses.replace(opts["filters"], leader_card=team["leader"], require=tuple(team["members"]))
    try:
        return next(iter(_search_rows(eng, music_id, pin, opts, 1, cancel)[1]), None)
    except ondemand.Unfunded:
        return None


def _served_value(eng, music_id: str, team: Mapping, opts: Mapping, cancel) -> float | None:
    """The team of the row `team` on `eng`'s chart (released here), scored directly at the number a search
    serves it at (`Engine.served_value`): its best board, or on the account its plan within the materials
    for that chart. None when only a search can say."""
    try:
        return eng.served_value(
            music_id,
            team["leader"],
            team["members"],
            opts.get("assumptions"),
            opts["objective"],
            cancel=cancel,
        )
    finally:
        eng.release()


def _search_rows_many(
    eng, music_ids: Sequence[str], filters, opts: Mapping, top: int, cancel, progress=None, proposed=None
) -> list[tuple[dict, list[dict]]]:
    """`_search_rows` for several songs of one engine (released here), in order. An engine that
    plans within the materials searches them TOGETHER (`Engine.search_many`: every song's
    board plans in one dispatch, so its workers do not wait between one song's steps); any other
    engine searches them one after another. Together, each song's rows are those its search
    serves, with the rows served before beside them, but without the climb a one-song search by
    Max adds (`Engine.search_many`): no row is lower than the search alone serves, and by Max a
    song searched alone can serve more. `progress`: where the songs are (`Engine.search_many`'s
    events), song by song. `proposed`: each song's teams by the team screen (`Engine.screen`),
    planned and served in place of a search; when none of a song's can be, the engine searches. Their boards
    are bought from tables where the request is one of those (`ondemand.buys_from_tables`)."""
    import ondemand  # noqa: PLC0415

    objective = opts["objective"]
    own = {"assumptions": opts["assumptions"]} if opts.get("assumptions") is not None else {}
    try:
        together = getattr(eng, "search_many", None)
        payloads = None
        if proposed is not None and together is not None:
            asked = opts.get("basis", ""), opts.get("assumptions"), opts.get("play") or ()
            tables = ondemand.buys_from_tables(*asked, filters)
            try:
                payloads = together(
                    list(music_ids),
                    filters,
                    cancel=cancel,
                    top=max(top, 3),
                    objective=objective,
                    need=max(top, 3),
                    proposed=proposed,
                    **({"tables": True} if tables else {}),
                    **({} if progress is None else {"progress": progress}),
                    **own,
                )
            except ondemand.Unplanned as exc:  # no plan for any of a song's teams
                print(f"rating: {exc}; searching without the team screen", file=sys.stderr, flush=True)
        if payloads is not None:
            pass
        elif together is not None and len(music_ids) > 1:
            payloads = together(
                list(music_ids),
                filters,
                cancel=cancel,
                top=max(top, 3),
                objective=objective,
                need=max(top, 3),
                **({} if progress is None else {"progress": progress}),
                **own,
            )
        else:
            payloads = []
            for k, music_id in enumerate(music_ids):
                if progress is not None:
                    progress({"phase": "search", "done": k, "total": len(music_ids), "song": music_id})
                payloads.append(
                    eng.search(
                        music_id,
                        filters,
                        emit=None,
                        cancel=cancel,
                        top=max(top, 3),
                        objective=objective,
                        need=max(top, 3),
                        **own,
                    )
                )
    finally:
        eng.release()
    return [(payload, _rows_of(payload, top, objective)) for payload in payloads]


def _rows_of(payload: Mapping, top: int, objective: str) -> list[dict]:
    """A search's first `top` teams with their rating (by Max or by expected)."""
    rows = []
    for r in (payload.get("ranking") or [])[:top]:
        value = r.get("song_max") if objective == "max" and r.get("song_max") is not None else r.get("best")
        rows.append(
            {
                "leader": r["leader"],
                "members": r["members"],
                "member_names": r.get("member_names"),
                "leader_name": r.get("leader_name"),
                "expected": r.get("best"),
                "max": r.get("song_max"),
                "rating": rating.song_rating(float(value or 0)),
                "member_order": r.get("member_order"),
                "refined": r.get("refined"),
                # False: a solve of the team's plan within the materials stopped on its node limit
                **({"plan_optimal": r["plan_optimal"]} if "plan_optimal" in r else {}),
                # who bought the row's plan, for its detail to ask for the same one
                **({"planner": r["planner"]} if "planner" in r else {}),
            }
        )
    return rows


def _value(row: Mapping, objective: str) -> float:
    """The figure a row is rated by: its Max, or its expected score (`objective`)."""
    v = row.get("max") if objective == "max" and row.get("max") is not None else row.get("expected")
    return float(v or 0)


def _entry(song: Mapping, payload: dict, rows: list[dict], current: Mapping) -> dict:
    mine = current.get(song["music_id"]) or {}
    best = rows[0]["rating"] if rows else 0
    per_song = {m: int(v["rating"]) for m, v in current.items()}
    return {
        **song,
        "rows": rows,
        "rating": best,
        "current_rating": int(mine.get("rating") or 0),
        "gain": rating.gain(per_song, song["music_id"], best),
        "seconds": payload.get("seconds"),
        "materials_failed": payload.get("materials_failed") or [],
        **({"partial": payload["partial"]} if payload.get("partial") else {}),
        **({"tables_declined": payload["tables_declined"]} if payload.get("tables_declined") else {}),
        "basis": payload.get("basis"),
    }


def _border(value: float) -> float:
    """The highest value that still rates as `value` does (`rating.song_rating`): another
    chart's team must score above it to rate higher."""
    return float(rating.song_rating(value) * rating.RATING_DENOMINATOR)


def _team(row: Mapping) -> tuple:
    return row["leader"], tuple(sorted(row["members"]))


def _probe(entry: dict, first: dict, opts: Mapping, engine_for, cancel) -> tuple[float | None, dict | None]:
    """`(value, row or None)`: the nominal #1 team on the song's other chart, scored directly
    (`_served_value`, no row), else searched pinned to the team (its row)."""
    other, music_id = entry["contender"]["difficulty"], entry["music_id"]
    value = _served_value(engine_for(other), music_id, first, opts, cancel)
    if value is not None:
        return value, None
    row = _pinned_row(engine_for(other), music_id, first, opts, cancel)
    return (None if row is None else _value(row, opts["objective"])), row


def _probe_many(entries: Mapping[int, dict], opts: Mapping, engine_for, cancel) -> dict[int, tuple]:
    """`_probe` for several songs at once, `{key: (value, row or None)}`: the nominal #1 team of
    each `entries[key]` on its song's other chart. The teams one engine plans within the
    materials are planned TOGETHER in its workers (`Engine.planned_values`), a plan per worker
    instead of one song after another; every other team goes through `_probe`. The same
    figures as `_probe` song by song."""
    objective = opts["objective"]
    out: dict[int, tuple] = {}
    by_chart: dict[str, list[int]] = {}
    for k, entry in entries.items():
        if entry.get("rows"):
            by_chart.setdefault(entry["contender"]["difficulty"], []).append(k)
    for other, keys in by_chart.items():
        _cancelled(cancel)
        eng = engine_for(other)
        try:
            batch = getattr(eng, "planned_values", None)
            values = (
                batch(
                    [
                        (
                            entries[k]["music_id"],
                            entries[k]["rows"][0]["leader"],
                            entries[k]["rows"][0]["members"],
                        )
                        for k in keys
                    ],
                    opts.get("assumptions"),
                    objective,
                    cancel,
                )
                if batch is not None and len(keys) > 1
                else None
            )
        finally:
            eng.release()
        for position, k in enumerate(keys):
            if values is not None and values[position] is not None:
                out[k] = (values[position], None)
            else:
                out[k] = _probe(entries[k], entries[k]["rows"][0], opts, engine_for, cancel)
    return out


def _other_earns(
    entry: Mapping, probe: float | None, objective: str, screened: Mapping | None = None
) -> bool:
    """Whether the other chart earns its teams' search or plans: the nominal #1's `probe` there, or both
    charts by the team screen (`screened`), against the nominal #1's rating border."""
    if not entry["rows"]:
        return False
    served = _value(entry["rows"][0], objective)
    gap = chart_check.RATING_MAX_GAP if objective == "max" else chart_check.CHART_SEARCH_GAP
    if screened is not None:
        here = screened[entry["music_id"], entry["difficulty"]][0][0]
        there = screened[entry["music_id"], entry["contender"]["difficulty"]][0][0]
        probe, gap = served * there / here, chart_check.SCREENED_GAP
    return chart_check.reaches(_border(served), probe, gap)


def _from_the_screen(opts: Mapping) -> tuple[bool, bool]:
    """What the team screen gives a run: whether its values order the songs, and whether its teams are
    the ones planned, with nothing searched.

    With the resets free its teams are those of a whole search or better. Under a cap on them its songs
    are in the right order and its teams are not. Where neither has been compared (a price or a gain asked of each
    reset, materials that do not come back, boards as they are, a Multi run, and by the expected score
    the maxed account) it gives nothing."""
    import ondemand  # noqa: PLC0415

    basis, a = opts.get("basis", ""), opts.get("assumptions")
    play = opts.get("play") or ()
    each = opts.get("mode") != "one" and int(opts.get("teams") or 3) <= ondemand.SCREEN_ROWS
    if ondemand.screen_covers(basis, a, opts["objective"], play):
        return True, each
    if a is None or (not a.infinite and (a.no_refund or a.reset_min_gain)):
        return False, False
    if not ondemand.screen_reads(basis, a, play):
        return False, False
    return True, each and a.max_resets is None


def searched(opts: Mapping, screen: bool) -> int:
    """How many of `opts["songs"]` `songs_to_search` goes on with; `screen`: whether the team screen can
    answer here."""
    count = len(opts["songs"])
    every = opts.get("picked", True) or (screen and _from_the_screen(opts)[1])
    return count if every else min(count, SEARCHED)


def songs_to_search(opts: Mapping, engine_for, emit, cancel) -> tuple[list[dict], dict | None]:
    """`(the songs of opts["songs"] the run searches, {(song, difficulty): its teams by the team
    screen} or None)`.

    The songs the player ticked (`picked`, and so is a run that does not say) are all searched. Else
    the screen values every song on both its charts: where its teams are planned too, a song costs so
    little that they all go on; elsewhere the first `SEARCHED` by those values do. Without the screen the
    first ones by what their charts pay do, which is the order they come in (`song_pool`)."""
    songs = list(opts["songs"])
    values, teams = _from_the_screen(opts) if engine_for is not None else (False, False)
    if teams:
        screened = _screened_songs(songs, opts, True, engine_for, emit, cancel)
        if screened is not None:
            return songs, screened
        values = False
    if opts.get("picked", True) or len(songs) <= SEARCHED:
        return songs, None
    screened = _screened_songs(songs, opts, False, engine_for, emit, cancel) if values else None
    if screened is not None:
        best: dict[str, float] = {}
        for (music_id, _difficulty), rows in screened.items():
            best[music_id] = max(rows[0][0], best.get(music_id, 0.0))
        first = {s["music_id"] for s in sorted(songs, key=lambda s: -best[s["music_id"]])[:SEARCHED]}
        # in the order they came: one team's common boards are planned for the first of them
        return [s for s in songs if s["music_id"] in first], None
    return songs[:SEARCHED], None


def _screened_songs(
    songs: Sequence[Mapping], opts: Mapping, teams: bool, engine_for, emit, cancel
) -> dict | None:
    """`{(song, difficulty): its teams by the team screen}` for every song's nominal chart and its
    `contender`, or None when the screen has no answer (`Engine.screen`). `teams`: those to plan; else
    each chart's best by the Max with the resets free, which orders the songs under a cap too. The charts
    are screened together, on one engine: what the account gives is the same on both."""
    import ondemand  # noqa: PLC0415

    a, objective = opts.get("assumptions"), opts["objective"]
    keys = [(s["music_id"], s["difficulty"]) for s in songs]
    keys += [(s["music_id"], s["contender"]["difficulty"]) for s in songs if s.get("contender")]
    table = chart_table()
    if any(difficulty not in table.get(music_id, {}) for music_id, difficulty in keys):
        return None  # the search names the chart that is missing
    charts = {(music_id, difficulty): table[music_id][difficulty] for music_id, difficulty in keys}
    # songs of one cast one after another: they share the boards' tables
    order = sorted(charts, key=lambda k: (sorted(charts[k].singers or ()), k[0], keys.index(k)))
    done: dict[str, None] = {}

    def told(key: tuple[str, str]) -> None:
        if key[0] not in done:
            event = {"type": "progress", "stage": "songs", "done": len(done), "total": len(songs)}
            emit({**event, "song": key[0]})
            done[key[0]] = None

    eng = engine_for(min(s["difficulty"] for s in songs))
    try:
        if getattr(eng, "screen", None) is None:
            return None
        how = {"cancel": cancel, "told": told}
        ordered = {k: charts[k] for k in order}
        if not teams:
            if a is not None and a.max_resets is not None:
                a = dataclasses.replace(a, max_resets=None)
            return eng.screen_first(ordered, opts["filters"], assumptions=a, keep=1, **how)
        if ondemand.screen_covers(opts.get("basis", ""), a, objective, opts.get("play") or ()):
            # one row asked for is the first of three: the teams planned beside the rows are counted
            # from the last row, and the best plan may be of a team the screen leaves further down
            keep = max(int(opts.get("teams") or 3), 3)
            return eng.screen(ordered, opts["filters"], assumptions=a, objective=objective, keep=keep, **how)
        keep = plan_cut.SCREENED_MORE.first
        return eng.screen_first(ordered, opts["filters"], assumptions=a, expected=True, keep=keep, **how)
    finally:
        eng.release()


def _check_chart(
    entry: dict,
    opts: Mapping,
    engine_for,
    current: Mapping,
    cancel,
    probe: tuple | None = None,
    searched: tuple | None = None,
    screened: bool = False,
) -> dict:
    """`entry` on its song's other chart when that one rates higher, else `entry`; either way with
    its `chart_check` (what was tried) and, when the other chart rates higher, the song's own answer
    as `other_chart`, for the page to go back to. The holomem's rating adds her songs up, so any
    higher rating counts, by the game's own rounding (`rating.song_rating`). It
    keeps a song's best difficulty, so the holomem's best run of a song may be on HARD (an EXPERT
    with many slide points pays each note less). The walk is every goal's
    (`chart_check.try_other`): the nominal #1 team is scored there first (`_probe`); only a probe
    near enough to the nominal #1's rating border earns a full search (`_other_earns`); the other
    chart's #1 is the better of that search's #1 and the probe (a search is not a ceiling: it can settle
    below a team already scored). A tie keeps the nominal chart. `screened`: the team screen looked at
    both charts, so there is no probe: `searched` is the other chart's answer, or None when it does not
    earn one."""
    other = entry["contender"]
    rows = entry["rows"]
    check: dict = {
        "difficulty": entry["difficulty"],
        "level": entry.get("level"),
        "other": other["difficulty"],
        "other_level": other.get("level"),
        "rating": entry["rating"],
        "searched": False,
        "better": False,
        "wins": False,
        "estimate": False,
    }
    if not rows:
        return {**entry, "chart_check": check}
    first, unserved = rows[0], []
    teams = int(opts.get("teams") or 3)
    objective = opts["objective"]

    def searching() -> tuple[dict, list[dict]]:
        _cancelled(cancel)
        # `searched`: the other chart's full search, when the caller ran it with other songs'
        if searched is not None:
            return searched
        eng = engine_for(other["difficulty"])
        return _search_rows(eng, entry["music_id"], opts["filters"], opts, teams, cancel)

    def pinned() -> dict | None:
        _cancelled(cancel)
        row = _pinned_row(engine_for(other["difficulty"]), entry["music_id"], first, opts, cancel)
        if row is None:
            unserved.append(f"{first['leader']}: no plan on {other['difficulty']} for the team scored there")
        return row

    _cancelled(cancel)
    if screened:
        found = chart_check.Tried(None, searched is not None, *(searched or (None, [])))
        return _on_other_chart(entry, check, found, teams, current)
    tried = chart_check.try_other(
        probe=lambda: probe if probe is not None else _probe(entry, first, opts, engine_for, cancel),
        reaches=lambda figure: _other_earns(entry, figure, objective),
        search=searching,
        pinned=pinned,
        value=lambda row: _value(row, objective),
        team=_team,
    )
    answer = _on_other_chart(entry, check, tried, teams, current)
    if unserved:
        # worth more there than every team of the search, and not among the rows: the song says so
        check["unserved"] = True
        answer["materials_failed"] = [*(answer.get("materials_failed") or ()), *unserved]
        answer["partial"] = (answer.get("partial") or 0) + 1
    return answer


def _on_other_chart(entry: dict, check: dict, tried: chart_check.Tried, teams: int, current: Mapping) -> dict:
    """`_check_chart`'s answer from what was `tried` on the other chart (`entry["contender"]`)."""
    other = entry["contender"]
    check["probe_rating"] = rating.song_rating(tried.probe) if tried.probe is not None else None
    if not tried.searched:
        return {**entry, "chart_check": check}
    payload, alt = tried.payload, tried.rows[:teams]
    check.update(searched=True, other_rating=alt[0]["rating"] if alt else None)
    if not alt or alt[0]["rating"] <= entry["rating"]:
        return {**entry, "chart_check": check}
    # a song of a sum: any higher rating counts (`chart_check`)
    check.update(chart_check.gained(entry["rating"], alt[0]["rating"]), wins=True)
    there = _entry(
        {**entry, "difficulty": other["difficulty"], "level": other.get("level")}, payload, alt, current
    )
    return {**there, "chart_check": check, "other_chart": {**entry, "chart_check": check}}


def run_each_song(
    opts: Mapping,
    *,
    engine_for: Callable[[str], Any],
    emit: Callable[[dict], None],
    cancel=None,
) -> dict:
    """One search per song of `opts["songs"]` (each `{music_id, difficulty, ...}`), the
    holomem leading. `engine_for(difficulty)` -> an acquired engine (released here). Emits a
    `song` event per song as it is done, and `progress` events as the songs of an engine go
    through it together: one as each song's teams start being searched (`song`, `done` songs
    of `total`), then, when their boards are planned within the materials in one batch, one
    after each plan that comes back (`sub` "materials", `done` of `total` plans) and one as
    each song's answer is put together (`sub` "answers"). Then each song with a `contender` (its other chart,
    `{difficulty, level}`) is tried there (`_check_chart`), the songs grouped by that chart;
    a song whose other chart rates higher is sent again (`song`), with both. The other charts are
    probed in one batch too, so their `progress` (`stage` "charts") says the probes of `total`
    songs start (`sub` "probes"), then names each other chart that earns a full search (`sub`
    "search", with its batch of plans as above), then each song as its check is settled.

    The team screen looks at every song on both its charts first (`songs_to_search`; a `progress` per
    song), and one `songs` event names the songs that go on. Where its teams are planned, nothing is
    searched and no team is probed. Where it does not reach, all is as above."""
    current = opts.get("current") or {}
    objective = opts["objective"]
    teams = int(opts.get("teams") or 3)
    songs, screened = songs_to_search(opts, engine_for, emit, cancel)
    emit({"type": "songs", "songs": [s["music_id"] for s in songs]})
    # by difficulty, so each engine is started once and searches its songs together
    order = sorted(range(len(songs)), key=lambda k: (songs[k]["difficulty"], k))
    results: dict[int, dict] = {}
    done = lost = 0

    def teams_on(difficulty: str, group: Sequence[int]) -> dict | None:
        if screened is None:
            return None
        return {songs[k]["music_id"]: screened[songs[k]["music_id"], difficulty] for k in group}

    for difficulty in dict.fromkeys(songs[k]["difficulty"] for k in order):
        group = [k for k in order if songs[k]["difficulty"] == difficulty]
        _cancelled(cancel)

        def progress(ev: Mapping, before: int = done) -> None:
            if ev["phase"] == "plans":
                emit(
                    {
                        "type": "progress",
                        "stage": "songs",
                        "sub": "materials",
                        "done": ev["done"],
                        "total": ev["total"],
                    }
                )
                return
            emit(
                {
                    "type": "progress",
                    "stage": "songs",
                    **({"sub": "answers"} if ev["phase"] == "answers" else {}),
                    "done": before + ev["done"],
                    "total": len(order),
                    "song": ev["song"],
                }
            )

        # the first song's event comes from here: an engine that tells nothing still says it
        seen_first = [False]

        def told(ev: Mapping, progress=progress, seen_first=seen_first) -> None:
            if ev["phase"] == "search" and ev["done"] == 0 and not seen_first[0]:
                seen_first[0] = True
                return
            if ev["phase"] == "search" and screened is not None:
                return  # its teams are known: told by the screen
            progress(ev)

        if screened is None:
            progress({"phase": "search", "done": 0, "total": len(group), "song": songs[group[0]]["music_id"]})
        found = _search_rows_many(
            engine_for(difficulty),
            [songs[k]["music_id"] for k in group],
            opts["filters"],
            opts,
            teams,
            cancel,
            told,
            teams_on(difficulty, group),
        )
        for k, (payload, rows) in zip(group, found):
            results[k] = _entry(songs[k], payload, rows, current)
            lost += payload.get("partial") or 0
            emit({"type": "song", "song": results[k]})
        done += len(group)
    checks = sorted(
        (k for k in range(len(songs)) if songs[k].get("contender")),
        key=lambda k: (songs[k]["contender"]["difficulty"], k),
    )
    # every song's nominal #1 on its other chart, the plans within the materials in one batch
    probing = bool(checks) and screened is None
    if probing:
        emit({"type": "progress", "stage": "charts", "sub": "probes", "done": 0, "total": len(checks)})
    probes = _probe_many({k: results[k] for k in checks}, opts, engine_for, cancel) if probing else {}
    # the other charts that earn a full search, each engine's together
    full: dict[int, tuple] = {}
    gated = [k for k in checks if _other_earns(results[k], probes.get(k, (None,))[0], objective, screened)]
    for other in dict.fromkeys(songs[k]["contender"]["difficulty"] for k in gated):
        group = [k for k in gated if songs[k]["contender"]["difficulty"] == other]
        _cancelled(cancel)

        def searching(ev: Mapping, before: int = len(full)) -> None:
            if ev["phase"] == "plans":
                emit(
                    {
                        "type": "progress",
                        "stage": "charts",
                        "sub": "materials",
                        "done": ev["done"],
                        "total": ev["total"],
                    }
                )
            elif ev["phase"] == "search":
                emit(
                    {
                        "type": "progress",
                        "stage": "charts",
                        "sub": "search",
                        "done": before + ev["done"],
                        "total": len(gated),
                        "song": ev["song"],
                    }
                )

        found = _search_rows_many(
            engine_for(other),
            [songs[k]["music_id"] for k in group],
            opts["filters"],
            opts,
            teams,
            cancel,
            searching,
            teams_on(other, group),
        )
        full.update(zip(group, found))
        lost += sum(payload.get("partial") or 0 for payload, _rows in found)
    for done, k in enumerate(checks):
        _cancelled(cancel)
        emit(
            {
                "type": "progress",
                "stage": "charts",
                "done": done,
                "total": len(checks),
                "song": songs[k]["music_id"],
            }
        )
        checked = _check_chart(
            results[k],
            opts,
            engine_for,
            current,
            cancel,
            probes.get(k),
            full.get(k),
            screened is not None,
        )
        results[k] = checked
        lost += "unserved" in checked["chart_check"]
        if checked["chart_check"]["better"]:
            emit({"type": "song", "song": checked})
    out = [results[k] for k in range(len(songs))]
    return {
        "mode": "each",
        "objective": objective,
        "songs": out,
        # teams of any song a failure left out, on either of its charts
        **({"partial": lost} if lost else {}),
        "predicted": predicted(current, {s["music_id"]: s["rating"] for s in out}),
        # her rating on each song now: the page counts the prediction again when a song is shown on
        # its other chart
        "current_ratings": {m: int(v["rating"]) for m, v in current.items()},
    }


def _planned_on_other_charts(
    rows: Sequence[Mapping], contenders: Mapping, opts: Mapping, engine_for, cancel
) -> dict[tuple[int, str], dict]:
    """`{(row, song): {"expected", "max", "board_state"}}`: each row's team planned within the
    materials on each song's other chart, for the run's objective (`Engine.planned_results`), those of
    one difficulty together in the workers. Without the teams that have no plan there, and empty
    with boards that are not re-planned."""
    asked: dict[str, list[tuple[int, str]]] = {}
    for i, row in enumerate(rows):
        for c in row["charts"]:
            if c["music_id"] in contenders:
                asked.setdefault(contenders[c["music_id"]]["difficulty"], []).append((i, c["music_id"]))
    out: dict[tuple[int, str], dict] = {}
    for other, keys in asked.items():
        _cancelled(cancel)
        eng = engine_for(other)
        try:
            batch = getattr(eng, "planned_results", None)
            teams = [(music_id, rows[i]["leader"], rows[i]["members"]) for i, music_id in keys]
            got = batch(teams, opts.get("assumptions"), opts["objective"], cancel) if batch else ()
        finally:
            eng.release()
        out.update({key: plan for key, plan in zip(keys, got) if plan is not None})
    return out


def _team_on_other_chart(
    music_id: str, row: Mapping, other: str, opts: Mapping, engine_for, cancel, planned: Mapping | None = None
) -> dict | None:
    """`row`'s team on `music_id`'s `other` chart, on the song's own board, as a search pinned to
    it serves it: `{"expected", "max", "refined", "board_state"}` (`pinned`: a whole result the
    row can take), or None when it cannot be scored there. With boards re-planned within the
    materials the team is planned once on that chart for the run's objective (`planned`,
    `_planned_on_other_charts`): its figures and its board come from that one plan. Otherwise it is scored directly first
    (`_served_value`, the figure the run is rated by), and only a team that rates higher than
    on its nominal chart is searched pinned for its whole row, the figures the song's detail then
    shows (the row carries no board then)."""
    if planned is not None:
        return {**planned, "refined": False, "pinned": True}
    value = _served_value(engine_for(other), music_id, row, opts, cancel)
    nominal = next(c for c in row["charts"] if c["music_id"] == music_id)
    if value is not None and rating.song_rating(value) <= int(nominal["rating"]):
        return {"expected" if opts["objective"] != "max" else "max": value, "pinned": False}
    _cancelled(cancel)
    got = _pinned_row(engine_for(other), music_id, row, opts, cancel)
    if got is None:
        return None
    return {**{k: got[k] for k in ("expected", "max", "refined")}, "board_state": None, "pinned": True}


def _other_charts(payload: dict, songs: Sequence[Mapping], opts: Mapping, engine_for, cancel) -> None:
    """Each served team of "One team" with every song on its own board, tried on each song's other
    chart (`contender`, within the level, as "A team per song" tries it): the holomem's rating
    keeps a song's best difficulty, so a song the team rates higher on there is played there. The
    rows are re-rated (`rating.merged_value`) and re-ranked; each tried song carries its
    `chart_check`. Only the served teams are tried: no team is searched on the other chart."""
    contenders = {s["music_id"]: s["contender"] for s in songs if s.get("contender")}
    rows = payload.get("rows") or []
    if not contenders or not rows:
        return
    objective = opts["objective"]
    by_max = objective == "max"
    current = {m: int(v["rating"]) for m, v in (opts.get("current") or {}).items()}
    planned = _planned_on_other_charts(rows, contenders, opts, engine_for, cancel)
    for i, row in enumerate(rows):
        # with boards re-planned within the materials the row names each song's board state: a
        # song moves to its other chart only with that chart's board
        boards = row.get("board_state") if isinstance(row.get("board_state"), list) else None
        for j, c in enumerate(row["charts"]):
            other = contenders.get(c["music_id"])
            if other is None:
                continue
            _cancelled(cancel)
            got = _team_on_other_chart(
                c["music_id"],
                row,
                other["difficulty"],
                opts,
                engine_for,
                cancel,
                planned.get((i, c["music_id"])),
            )
            figure = None if got is None else got.get("max" if by_max else "expected")
            check = {
                "difficulty": c["difficulty"],
                "level": c.get("level"),
                "other": other["difficulty"],
                "other_level": other.get("level"),
                "rating": int(c["rating"]),
                "other_rating": rating.song_rating(figure) if figure is not None else None,
                "wins": False,
            }
            if (
                got is not None
                and got["pinned"]
                and (boards is None or got["board_state"] is not None)
                and check["other_rating"] > check["rating"]
            ):
                check["wins"] = True
                if boards is not None:
                    boards[j] = got["board_state"]
                c.update(
                    key=f"{c['music_id']}/{other['difficulty']}",
                    difficulty=other["difficulty"],
                    level=other.get("level"),
                    expected=got["expected"],
                    max=got["max"],
                    rating=check["other_rating"],
                    refined=got["refined"],
                )
            c["chart_check"] = check
        rated = [float((c["max"] if by_max else c["expected"]) or 0) for c in row["charts"]]
        row["rating"] = rating.merged_rating(
            rating.merged_value(rated, [c["music_id"] for c in row["charts"]], current)
        )
        row["best"] = sum(float(c["expected"] or 0) for c in row["charts"]) / len(row["charts"])
        row["song_max"] = sum(float(c["max"] or 0) for c in row["charts"]) / len(row["charts"])
    # the search's order among equals is kept (a stable sort)
    rows.sort(key=lambda r: (-r["rating"], -(r["song_max"] if by_max else r["best"])))


def run_one_team(
    opts: Mapping,
    *,
    engine_for: Callable[[tuple[str, ...], frozenset | None], Any],
    emit: Callable[[dict], None],
    cancel=None,
    other_engine_for: Callable[[str], Any] | None = None,
) -> dict:
    """One team for the songs of `opts["songs"]` (`engine_for(chart keys, board cast)` -> an
    acquired engine, released here). With every song on its own board (`one_board` off, or one
    song), the served teams are then tried on each song's other chart (`_other_charts`,
    `other_engine_for(difficulty)` -> an acquired engine of one difficulty). With ONE board for
    every song each song's other chart is in the engine, and each row plays a song at the chart
    that rates higher on its setup."""
    chosen, _teams = songs_to_search({**opts, "mode": "one"}, other_engine_for, emit, cancel)
    songs_ = chosen[:MAX_MERGED_SONGS]
    emit({"type": "songs", "songs": [s["music_id"] for s in songs_]})
    keys = tuple(f"{s['music_id']}/{s['difficulty']}" for s in songs_)
    current = opts.get("current") or {}
    objective = opts["objective"]
    cast = None
    by_key = {f"{s['music_id']}/{s['difficulty']}": s for s in songs_}
    if len(keys) > 1 and opts.get("one_board", True):
        cast = one_board_cast(opts["holomem"], [s.get("singer_type") or "" for s in songs_])
        # ONE setup for every song: each song's other chart (within the level) is rated on it
        # too, and the song is played at whichever rates higher there (`common_board.rating_setup`;
        # with the boards as they are, the same captured boards score both)
        for s in songs_:
            other = s.get("contender")
            if other:
                key = f"{s['music_id']}/{other['difficulty']}"
                by_key[key] = {**s, "difficulty": other["difficulty"], "level": other.get("level")}
                keys = (*keys, key)
    emit({"type": "progress", "stage": "songs", "done": 0, "total": 1})
    eng = engine_for(keys, cast)
    try:
        payload = eng.search_merged(
            opts["filters"],
            current={m: int(v["rating"]) for m, v in current.items()},
            objective=objective,
            emit=emit,
            cancel=cancel,
            top=int(opts.get("teams") or 3),
            **({"assumptions": opts["assumptions"]} if opts.get("assumptions") is not None else {}),
        )
    finally:
        eng.release()
    per_song = {m: int(v["rating"]) for m, v in current.items()}
    for row in payload.get("rows") or []:
        for c in row["charts"]:
            s = by_key.get(c["key"]) or {}
            c.update({k: s.get(k) for k in ("music_id", "title", "difficulty", "level")})
    if cast is None and other_engine_for is not None:
        emit({"type": "progress", "stage": "charts", "done": 0, "total": 1})
        _other_charts(payload, songs_, opts, other_engine_for, cancel)
    for row in payload.get("rows") or []:
        for c in row["charts"]:
            c["current_rating"] = int((current.get(c["music_id"]) or {}).get("rating") or 0)
            # what this song alone adds to the holomem's rating (her three best songs), as
            # "A team per song" reports it; above her record is not the same thing
            c["gain"] = rating.gain(per_song, str(c["music_id"] or ""), int(c.get("rating") or 0))
        row["predicted"] = predicted(current, {c["music_id"]: c["rating"] for c in row["charts"]})
    return {
        "mode": "one",
        "objective": objective,
        "songs": songs_,
        **payload,
        "predicted": (payload.get("rows") or [{}])[0].get("predicted"),
    }
