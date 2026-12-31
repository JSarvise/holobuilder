"""Searches run as jobs: `POST /api/search` (the Optimizer) and `POST /api/event/run`
(the Event page) each start one in a thread and answer its id; the page reads the
job's progress and result off `GET /events/<id>` as Server-Sent Events, and
`POST /cancel/<id>` stops it. The two job runners are here, beside the registry.
"""

from __future__ import annotations

import dataclasses
import json
import queue
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import chart_check

from hbuilder.errors import MissingInput
from hbweb import about, basis, config, songs

if TYPE_CHECKING:
    from hbweb.router import Handler


@dataclass
class Job:
    job_id: str
    events: queue.Queue[dict[str, Any]] = field(default_factory=queue.Queue)
    cancel: threading.Event = field(default_factory=threading.Event)
    done: bool = False
    single_reader: bool = False
    streamed: bool = False  # a page opened `GET /events/<id>`


JOBS: dict[str, Job] = {}
JOBS_LOCK = threading.Lock()
# A job whose stream no page opens within this time (the page closed right after starting it)
# is cancelled, and leaves the registry once it has ended: nothing would ever read it.
STREAM_GRACE_S = 120.0

# The stages an event job announces in its `plan` event (and `POST /api/event/run` answers).
EVENT_STAGES = (
    {
        "id": "build",
        "label": "Account basis",
        "detail": "every owned card at its real level and bloom, boards rebuilt for the song",
    },
    {"id": "score_search", "label": "Search by score", "detail": "two-stage search; its best is S_max"},
    {
        "id": "event_search",
        "label": "Search by event objective",
        "detail": "the same search ranking by the event objective",
    },
    {"id": "bound", "label": "Bound", "detail": "every member set that could still win, exact-scored"},
)


def launch(runner: Callable[[Job, Mapping], None], opts: Mapping, name: str) -> Job:
    """Register a new job and start `runner(job, opts)` in a daemon thread."""
    job = Job(job_id=uuid.uuid4().hex, single_reader=name == "upgrades")
    with JOBS_LOCK:
        JOBS[job.job_id] = job
    threading.Thread(target=runner, args=(job, opts), name=f"{name}-{job.job_id[:8]}", daemon=True).start()
    threading.Thread(target=_unclaimed, args=(job,), name=f"unclaimed-{job.job_id[:8]}", daemon=True).start()
    return job


def _unclaimed(job: Job, poll_s: float = 1.0) -> None:
    """Cancel `job` when no page opened its stream within STREAM_GRACE_S, then drop it from
    the registry once it has ended."""
    deadline = time.monotonic() + STREAM_GRACE_S
    while time.monotonic() < deadline:
        if job.streamed:
            return
        time.sleep(poll_s)
    if job.streamed:
        return
    job.cancel.set()
    while not job.done:
        time.sleep(poll_s)
    with JOBS_LOCK:
        if not job.streamed:
            JOBS.pop(job.job_id, None)


def ranked_value(row: Mapping, objective: str) -> float | None:
    """The figure a song search ranks a row by: its Max (`song_max`) for the Max objective,
    else its expectation (`best`: the score, or the MULTI SCORE contribution in Multi Live)."""
    if objective == "max" and row.get("song_max") is not None:
        return row["song_max"]
    return row.get("best")


def _promote_in_rows(alt: dict, mine: Mapping, objective: str) -> None:
    """`mine` (a team scored above the search's #1) made its leader's best team in `alt["rows"]`,
    the answer's teams grouped by leader, as `ranking` already serves it: the leader's previous
    best team and alternatives follow it (`ondemand.ALTERNATIVES` at most, `mine` not repeated);
    every other leader's group is kept as it was, and the groups are ordered as the search orders
    them."""
    import ondemand  # noqa: PLC0415

    rows = alt.get("rows")
    if not isinstance(rows, list):
        return
    team = sorted(mine["members"])

    out, placed = [], False
    for group in rows:
        if group["leader"] != mine["leader"]:
            out.append(group)
            continue
        placed = True
        before = [ondemand.alternative(group), *(group.get("alternatives") or [])]
        alternatives = [t for t in before if sorted(t["members"]) != team][: ondemand.ALTERNATIVES]
        out.append({**mine, "alternatives": alternatives})
    if not placed:
        out.append({**mine, "alternatives": []})
    by_max = objective == "max"
    out.sort(key=lambda t: -((t.get("song_max") or t["best"]) if by_max else t["best"]))
    alt["rows"] = out


@dataclass(frozen=True)
class Rows:
    """How a search's answer holds its teams, for `_check_chart`."""

    at: str  # the answer's key of its ranked rows, best first
    team: Callable[[Mapping], tuple[str, list[str]]]  # a row's (leader id, member ids)
    value: Callable[[Mapping, str], float | None]  # the figure rows are ranked by (`objective`)
    # what the player gets from a row: the figure the two charts are compared on
    gets: Callable[[Mapping, Mapping, str], float | None]
    # the answer with these rows, the probed team's among them (None where the search's own stays)
    promote: Callable[[dict, Any, list, str], None]
    # rows are placed by what the player gets, `value` breaking ties; else by `value` alone
    by_gets: bool = False


def _promote_score(alt: dict, mine: Mapping, rows: list, objective: str) -> None:
    alt["ranking"] = rows
    _promote_in_rows(alt, mine, objective)


SCORE_ROWS = Rows(
    at="ranking",
    team=lambda r: (r["leader"], list(r["members"])),
    value=ranked_value,
    gets=lambda _payload, r, objective: ranked_value(r, objective),
    promote=_promote_score,
)


def _promote_event(alt: dict, _mine: Mapping | None, rows: list, _objective: str) -> None:
    alt["rows"] = [{**r, "rank": k} for k, r in enumerate(rows, 1)]


def _event_rows() -> Rows:
    """An event answer's rows hold whole cards; they are ranked by the continuous `objective`, and
    the player gets whole points (`event_mode.played_figure`)."""
    import event_mode  # noqa: PLC0415

    return Rows(
        at="rows",
        team=lambda r: (r["leader"]["id"], [m["id"] for m in r["members"]]),
        value=lambda r, _objective: r.get("objective"),
        gets=event_mode.played_figure,
        promote=_promote_event,
        by_gets=True,
    )


def _check_chart(
    payload: dict,
    difficulty: str,
    contender: Mapping,
    filters,
    search_at,
    top: int,
    probe_at=None,
    *,
    objective: str,
    shape: Rows = SCORE_ROWS,
    quick: Callable[[list[tuple[str, list[str]]]], Mapping[str, float] | None] | None = None,
) -> dict:
    """The `chart` event that follows a song's result: is another chart of the song worth playing?
    (`chart_check.try_other`, on the figure the search ranks by.) The served #1 team is scored on
    the other chart directly (`probe_at(chart, leader, members)`, the number a search serves it
    at, `ondemand.Engine.served_value`), else by a search pinned to it (the account's boards,
    planned on that chart). With several others (`contender["others"]`) the one worth most to the
    answer's first teams is tried, by `quick(teams)` (`{difficulty: figure}`, `chart_check.quick_figures`),
    or by the #1's probe on each where that has no answer: one full search at most. `check` says what was tried: `better` when the other chart's #1 is
    worth more to the player (`payload` is then that chart's search), and `wins` when it is worth
    `chart_check.CHART_MIN_GAIN` more, from which the page shows it by itself. `gain` is the other
    chart's #1 over this one's; where its full search was not worth running (`searched` false), the
    same #1 team's there over its own here."""
    levels = contender.get("levels") or {}
    first = payload[shape.at][0]
    first_value = shape.value(first, objective)
    check: dict[str, Any] = {
        "difficulty": difficulty,
        "level": levels.get(difficulty),
        "objective": objective,
        "searched": False,
        "better": False,
        "wins": False,
        "estimate": False,
    }
    leader, members = shape.team(first)
    others = contender.get("others") or [contender["other"]]
    if len(others) > 1 and quick is not None:
        figures = quick([shape.team(row) for row in payload[shape.at][: chart_check.QUICK_TEAMS]])
        if figures:
            others = [max(others, key=figures.__getitem__)]
    other = others[0]
    pin = dataclasses.replace(filters, leader_member="", leader_card=leader, require=tuple(members))
    # what the player gets from the probed team, when a pinned search served it
    probed: float | None = None

    def pinned() -> dict | None:
        """The #1 team's row on `other`."""
        nonlocal probed
        answer = search_at(other, pin, top=1)
        row = next(iter(answer.get(shape.at) or []), None)
        probed = None if row is None else shape.gets(answer, row, objective)
        return row

    def probe_other() -> tuple[float | None, dict | None]:
        direct = probe_at(other, leader, members) if probe_at is not None else None
        if direct is not None:
            nonlocal probed
            probed = direct
            return direct, None
        row = pinned()
        return (None if row is None else shape.value(row, objective)), row

    def probe() -> tuple[float | None, dict | None]:
        """The #1 team on each of `others`; `other` stays at the one it is worth most on."""
        nonlocal other, probed
        best: tuple | None = None
        for other in others:
            probed = None
            figure, row = probe_other()
            if best is None or (figure is not None and (best[0] is None or figure > best[0])):
                best = figure, row, other, probed
        assert best is not None
        figure, row, other, probed = best
        return figure, row

    found: dict = {}

    def search() -> tuple[dict, list]:
        found.update(answer := search_at(other, filters, top=top))
        return answer, answer.get(shape.at) or []

    def order(row: Mapping) -> tuple[float, float]:
        got = shape.gets(found, row, objective)
        return (-1.0 if got is None else got, shape.value(row, objective) or 0.0)

    def team(row: Mapping) -> tuple:
        who, with_ = shape.team(row)
        return who, sorted(with_)

    tried = chart_check.try_other(
        probe=probe,
        reaches=lambda figure: bool(first_value) and chart_check.reaches(first_value or 0.0, figure),
        search=search,
        pinned=pinned,
        value=lambda row: shape.value(row, objective),
        team=team,
        order=order if shape.by_gets else None,
    )
    check.update(other=other, other_level=levels.get(other), probe=tried.probe)
    unchanged = {"type": "chart", "check": check, "payload": None}
    now = shape.gets(payload, first, objective)
    if not tried.searched:
        if now is not None and probed is not None:
            check["gain"] = chart_check.gained(now, probed)["gain"]
        return unchanged
    alt = tried.payload
    if tried.promoted is not None or shape.by_gets:
        # a full list is not cut for the row placed above it
        kept = max(top, len(tried.rows) - (tried.promoted is not None))
        shape.promote(alt, tried.promoted, tried.rows[:kept], objective)
    check.update(searched=True, other_best=shape.value(tried.rows[0], objective) if tried.rows else None)
    then = shape.gets(alt, tried.rows[0], objective) if tried.rows else None
    if not now or then is None:
        return unchanged
    check.update(chart_check.gained(now, then))
    if not check["better"]:
        return unchanged
    alt["chart_check"] = check
    return {"type": "chart", "check": check, "payload": alt}


def _chart_event(contender: Mapping, cancelled: type[Exception], run: Callable[[], dict]) -> dict:
    """`run()`'s `chart` event. A check that fails says so in its own (the answer before it
    stands); a cancel goes on, to end the job. `account`: the one on disk once the check ended, for
    the page to tell a check made on another account than the answer's (`about.account_stamp`)."""
    try:
        return {**run(), "account": about.account_stamp()}
    except cancelled:
        raise
    except Exception as exc:  # noqa: BLE001 -- the answer stands; say the check failed
        import traceback  # noqa: PLC0415

        print(traceback.format_exc(), flush=True)
        return {"type": "chart", "check": {"other": contender["other"], "error": str(exc)}, "payload": None}


def run_search_job(job: Job, opts: Mapping, *, engine_for: Callable[[str, str], Any] | None = None) -> None:
    """The job behind `POST /api/search` (the optimiser on demand):
    `ondemand.engine(basis, difficulty)` -- started once, kept alive
    -- then one joint search of the song. Events: `plan` -> `progress` (per
    round, with `best_so_far`) -> `result{payload}` -> `end`; or `cancelled` /
    `error` then `end`. `engine_for(basis, difficulty)` replaces the engine
    (tests)."""
    import ondemand  # noqa: PLC0415
    from job_progress import JobProgress  # noqa: PLC0415

    emit = JobProgress(job.events.put)
    t0 = time.monotonic()
    try:
        emit(
            {
                "type": "plan",
                "stages": [
                    {"id": "build", "label": "Load your account"},
                    {"id": "search", "label": "Search every leader and team"},
                    {"id": "refine", "label": "Refine the best teams"},
                ],
                "opts": {k: v for k, v in opts.items() if k not in ("filters", "assumptions")},
            }
        )
        basis_name, difficulty = opts["basis"], opts["difficulty"]
        assumptions = opts.get("assumptions")
        if engine_for is None:
            require_search_inputs(basis_name, bool(getattr(assumptions, "materials", False)))

        def engine_at(diff: str):
            # the engine keeps the account loaded between searches and reloads it when a
            # refresh moved its inputs (`ondemand.account_key`): instant when warm
            if engine_for is not None:
                return engine_for(basis_name, diff)
            common: dict[str, Any] = {
                "workers": basis.web_workers(),
                "levels": opts.get("levels"),
                "max_level": opts.get("max_level"),
                "play": opts.get("play") or ("mobile", False),
            }
            if assumptions is not None:
                return ondemand.engine(
                    basis_name,
                    diff,
                    assumptions=assumptions,
                    current_key=lambda: ondemand.account_key(diff),
                    **common,
                )
            return ondemand.engine(
                basis_name, diff, current_key=lambda: ondemand.basis_key(basis_name, diff), **common
            )

        # this request's plan options: one engine serves every option of the re-plan
        own = {"assumptions": assumptions} if assumptions is not None and engine_for is None else {}

        def search_at(diff: str, filters, *, top: int, progress=None, eng=None, **known) -> dict:
            eng = eng if eng is not None else engine_at(diff)
            try:
                return eng.search(
                    opts["song"],
                    filters,
                    emit=progress,
                    cancel=job.cancel,
                    top=top,
                    objective=opts["objective"],
                    # In general: the level the player clears, for each song's other chart
                    **({"clears": opts["clears"]} if opts.get("clears") and not opts["song"] else {}),
                    **({"setup": "song"} if opts.get("setup") == "song" else {}),
                    # one song by the Max: its teams from the team screen, where it covers the request
                    **({"screened": True} if opts["song"] and opts["objective"] == "max" else {}),
                    **own,
                    **known,
                )
            finally:
                if engine_for is None:
                    eng.release()  # `ondemand.engine` took it for this search

        def probe_at(diff: str, leader: str, members) -> float | None:
            # a team's served value on `diff` scored directly, or None (`Engine.served_value`)
            eng = engine_at(diff)
            try:
                value = getattr(eng, "served_value", None)
                return (
                    None
                    if value is None
                    else value(
                        opts["song"], leader, members, assumptions, opts["objective"], cancel=job.cancel
                    )
                )
            finally:
                if engine_for is None:
                    eng.release()

        def quick(teams) -> dict | None:
            # the teams on the song's other charts, on this engine's own boards (`Engine.quick_on`);
            # None where they cannot be scored: the check then values the #1 on each
            eng = engine_at(difficulty)
            try:
                on = getattr(eng, "quick_on", None)
                names = opts["contender"]["others"]
                return None if on is None else on(opts["song"], teams, names, opts["objective"])
            except ondemand.Cancelled:
                raise
            except Exception:  # noqa: BLE001 -- logged; the check goes on without it
                import traceback  # noqa: PLC0415

                print(traceback.format_exc(), flush=True)
                return None
            finally:
                if engine_for is None:
                    eng.release()

        emit({"type": "stage", "stage": "build", "state": "active"})
        first = engine_at(difficulty)
        emit({"type": "stage", "stage": "build", "state": "done"})
        emit({"type": "stage", "stage": "search", "state": "active"})
        top = opts.get("top") or ondemand.RANKING
        payload = search_at(difficulty, opts["filters"], top=top, progress=emit, eng=first)
        emit({"type": "result", "payload": payload, "elapsed_ms": round((time.monotonic() - t0) * 1000)})
        # after the answer: the song's other chart, checked while the page shows this one
        contender = opts.get("contender")
        if contender and payload.get("ranking"):
            event = _chart_event(
                contender,
                ondemand.Cancelled,
                lambda: _check_chart(
                    payload,
                    difficulty,
                    contender,
                    opts["filters"],
                    search_at,
                    top,
                    probe_at=probe_at,
                    quick=quick,
                    objective=opts["objective"],
                ),
            )
            event["elapsed_ms"] = round((time.monotonic() - t0) * 1000)
            emit(event)
    except ondemand.Cancelled:
        emit({"type": "cancelled", "elapsed_ms": round((time.monotonic() - t0) * 1000)})
    except KeyError as exc:
        emit({"type": "error", "message": str(exc.args[0] if exc.args else exc)})
    except MissingInput as exc:  # its message names the file and what to run
        emit({"type": "error", "message": str(exc)})
    except Exception as exc:  # noqa: BLE001 — every failure is an event, never a dead stream
        import traceback  # noqa: PLC0415

        print(traceback.format_exc(), flush=True)
        emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
    finally:
        job.done = True
        emit({"type": "end"})


def _event_song_info(opts: Mapping) -> dict:
    """The song block an event search reports: title, singer and length of the song,
    or for a Highlight run the pool's inputs (every song's singers and the charts on disk)."""
    import event_mode  # noqa: PLC0415

    titles, singers = songs.song_labels()
    seconds = next((d.get("playingSeconds") for d in songs.music_rows() if d.get("id") == opts["song"]), None)
    song_info = {"title": titles.get(opts["song"]), "singer": singers.get(opts["song"]), "seconds": seconds}
    if event_mode.is_highlight(opts["song"]):
        song_info = {
            "title": "Highlight",
            "music_rows": songs.music_rows(),
            "titles": titles,
            "singers": singers,
            # a level cap: each song at its own chart (`songs.chart_picks`)
            "charted": (
                set(songs.chart_note_counts(opts["difficulty"]) or ())
                if opts.get("max_level") is None
                else set(songs.chart_picks(opts["max_level"]))
            ),
        }
    return song_info


def require_search_inputs(basis_name: str, materials: bool) -> None:
    """`MissingInput` naming every file this search needs that is not on disk, and what builds
    them: one clear message before the search starts, instead of a failure deep inside it."""
    missing = config.missing_search_inputs(
        account=basis_name not in ("maxed", basis.MAXED_ACCOUNT_BASIS), materials=materials
    )
    if missing:
        names = ", ".join(str(p) for p in missing)
        raise MissingInput(
            f"This search needs data that is not on this PC: {names}. The refresh builds it from "
            "the game and your account: run refresh.cmd (./refresh.sh on Linux) in the holobuilder "
            "folder, or restart the app."
        )


def _check_event_chart(
    payload: dict, opts: Mapping, run: Callable[..., Any], common: Mapping, quick: Mapping | None = None
) -> dict:
    """`_check_chart` for an event search: the same request on the song's other charts."""
    import ondemand  # noqa: PLC0415

    asked = ondemand.parse_filters(opts.get("filters") or {})
    # Event Points in Multi Live: the other players bring the same MULTI SCORE whichever chart is
    # played, so both charts are valued in the room of the first answer
    room = payload.get("multi_points")
    # the last answer on each other chart: its full search, else the one pinned to the #1 team
    answers: dict[str, dict] = {}

    def search_at(difficulty: str, filters, *, top: int) -> dict:
        alt = answers[difficulty] = run(
            {
                **opts,
                "difficulty": difficulty,
                "filters": {k: v for k, v in dataclasses.asdict(filters).items() if v},
                "top": top,
                "contender": None,
                **({"room_others": room["others"]} if room else {}),
            },
            emit=lambda _event: None,
            # a search pinned to the #1 team is read for its figure
            **({} if filters == asked else {"detail_rows": 0}),
            **common,
        )
        if room and alt.get("multi_points"):
            alt["multi_points"]["others_typed"] = room["others_typed"]
        return alt

    result = _check_chart(
        payload,
        opts["difficulty"],
        opts["contender"],
        asked,
        search_at,
        opts["top"],
        objective=opts.get("rank") or "expected",
        shape=_event_rows(),
        quick=lambda _teams: quick,
    )
    alt = answers.get(result["check"]["other"])
    if alt and alt["rows"] and payload.get("point_options"):
        import event_mode  # noqa: PLC0415

        _add_point_options(alt)
        # A step of the integer base gains at least eight final points on either chart of
        # this song. A tie stays tied, but the rounded gain can cross the automatic switch.
        check = result["check"]
        verdicts = []

        def played(doc: dict, option: dict) -> int | None:
            row = {**doc["rows"][0], "event_points": option["points"][0]}
            return event_mode.played_figure({**doc, **option}, row, "expected")

        for first, other in zip(payload["point_options"], alt["point_options"], strict=True):
            now, then = played(payload, first), played(alt, other)
            verdicts.append(chart_check.gained(now, then) if now and then is not None else None)
        check["point_verdicts"] = verdicts
    return result


def _add_point_options(payload: dict) -> None:
    """A read-only change to the reward settings can use the rows already searched."""
    import event_mode  # noqa: PLC0415

    seconds = event_mode.HIGHLIGHT_SECONDS if payload.get("highlight") else payload.get("seconds_song")
    payload["point_options"] = event_mode.point_options(
        [r.get("event_points_base") for r in payload["rows"]],
        seconds,
        # Event Points in Multi Live: each row's solo Live figure follows the settings too
        [r.get("event_points_solo_base") for r in payload["rows"]] if payload.get("multi_points") else None,
    )


def run_event_job(job: Job, opts: Mapping, *, runner: Callable[..., Any] | None = None) -> None:
    """The job behind `POST /api/event/run`. Events: `plan` -> `stage` / `progress`
    (per stage) -> `result{payload}` -> `chart` (one song with a `contender`: its other chart,
    `_check_chart`) -> `end`; or `cancelled` / `error` then `end`.
    `runner` replaces `event_mode.run_account_search` (tests)."""
    import event_mode  # noqa: PLC0415
    from job_progress import JobProgress  # noqa: PLC0415

    emit = JobProgress(job.events.put)  # + eta_s / best_so_far on progress events
    t0 = time.monotonic()
    try:
        emit({"type": "plan", "stages": [dict(s) for s in EVENT_STAGES], "opts": dict(opts)})
        if runner is None:
            plan = (opts.get("assumptions") or {}) if isinstance(opts.get("assumptions"), dict) else {}
            require_search_inputs(
                str(opts.get("basis") or "account"),
                plan.get("boards") == "plan" and not plan.get("infinite"),
            )
        raw, event, _keys = event_mode.load_event_bundle(config.EVENT_BONUS_PATH, opts.get("event"))
        collection = (config.read_json(config.COLLECTION_PATH) or {}).get("cards") or {}
        song_info = _event_song_info(opts)
        if event_mode.is_highlight(opts["song"]):
            # the songs the Highlight draw favours (`event_mode.highlight_weights`)
            song_info["event_songs"] = event_mode.chapter_songs(raw, event)
        run: Callable[..., Any] = runner or event_mode.run_account_search
        common = {
            "cancel": job.cancel,
            "event": event,
            "collection": collection,
            "song_info": song_info,
            "workers": opts.get("workers") or basis.web_workers(),
        }
        contender = opts.get("contender")
        payload = run(opts, emit=emit, **common)
        quick = payload.pop("others_quick", None)
        if opts.get("point_options"):
            _add_point_options(payload)
        emit({"type": "result", "payload": payload, "elapsed_ms": round((time.monotonic() - t0) * 1000)})
        # after the answer: the song's other chart, checked while the page shows this one
        if contender and payload.get("rows"):
            chart = _chart_event(
                contender,
                event_mode.EventCancelled,
                lambda: _check_event_chart(payload, opts, run, common, quick),
            )
            chart["elapsed_ms"] = round((time.monotonic() - t0) * 1000)
            emit(chart)
    except event_mode.EventCancelled:
        emit({"type": "cancelled", "elapsed_ms": round((time.monotonic() - t0) * 1000)})
    except MissingInput as exc:  # its message names the file and what to run
        emit({"type": "error", "message": str(exc)})
    except Exception as exc:  # noqa: BLE001 — every failure is an event, never a dead stream
        import traceback  # noqa: PLC0415

        print(traceback.format_exc(), flush=True)
        emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
    finally:
        job.done = True
        emit({"type": "end"})


def cancel(h: Handler, job_id: str) -> None:
    """`POST /cancel/<id>`: ask a running job to stop."""
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if job is None:
        h.reply_json(404, {"error": "unknown job"})
        return
    job.cancel.set()
    h.reply_json(200, {"job_id": job_id, "cancelling": True})


def serve_events(h: Handler, job_id: str) -> None:
    """`GET /events/<id>`: the job's events as a Server-Sent Events stream, until `end`.

    An Upgrades job has one reader: the events are taken off its queue, so a second reader would split
    them (and the end) with the first. A second request while one reads is refused (409)."""
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        taken = job is not None and job.single_reader and job.streamed
        if job is not None and not taken:
            job.streamed = True
    if job is None:
        h.reply(404, b"unknown job", "text/plain; charset=utf-8")
        return
    if taken:
        h.reply(409, b"the job's events are already being read", "text/plain; charset=utf-8")
        return
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream")
    h.send_header("Cache-Control", "no-store")
    h.send_header("Connection", "keep-alive")
    # ThreadingHTTPServer + one thread per connection is what lets this
    # stream stay open while POST /cancel is still answerable.
    h.end_headers()
    try:
        while True:
            try:
                event = job.events.get(timeout=5.0)
            except queue.Empty:
                # A comment frame keeps proxies and the browser's own
                # idle timeout from closing a stream that is merely
                # between progress ticks.
                h.wfile.write(b": keepalive\n\n")
                h.wfile.flush()
                continue
            h.wfile.write(b"data: " + json.dumps(event).encode("utf-8") + b"\n\n")
            h.wfile.flush()
            if event.get("type") == "end":
                break
    except (BrokenPipeError, ConnectionResetError, OSError):
        # The page navigated away or the tab closed. Cancel the run --
        # a search nobody is watching should not keep a core busy.
        job.cancel.set()
    finally:
        with JOBS_LOCK:
            JOBS.pop(job_id, None)
