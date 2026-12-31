"""Challenge Live: the towers, their stages and the account's progress (`GET /api/tower`), and the
search of one stage (`POST /api/tower/run`, a job read off `/events/<id>`). The contract is
`TOWER-API.md`.

`src/hbuilder/domain/live_tower.py` holds the rules and `tower_mode.py` the search; here are the
read, with the names and the pictures a page needs, and the job.
"""

from __future__ import annotations

import dataclasses
import json
import threading
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from hbuilder.domain import live_tower
from hbuilder.errors import MissingInput
from hbweb import about, basis, config, inventory, jobs, songs

if TYPE_CHECKING:
    from hbweb.router import Handler

DIFFICULTIES = ("EASY", "NORMAL", "HARD", "EXPERT")
# the chance a player who states none accepts
MIN_CHANCE = 0.9
EACH_ORDER = 12  # the rows of every order but the one asked for, beside the ranking
# the difficulty the engine is built at: its charts are the stage's own, this only names the leaf
# it starts from (and the file whose change reloads it, the one with every difficulty)
ENGINE_DIFFICULTY = "HARD"
# what the game calls a reward that is not an item, and its picture (dumps/item_icons)
CURRENCY = {"STONE_TOTAL": ("Star Cubes", "img_resource_thumb_stonefree")}
# the tower jobs started, `{job id: (its kind, the job)}`, until they are seen `done`: a chart's
# search runs alone
_RUNNING: dict[str, tuple[str, jobs.Job]] = {}
_RUNNING_LOCK = threading.Lock()


def towers() -> list[live_tower.Tower]:
    """The towers on disk, [] before the tables arrive."""
    return live_tower.load_towers(
        config.read_json(config.TOWER_PATH) or [], config.read_json(config.TOWER_STAGE_PATH) or []
    )


def _missions() -> list[Mapping]:
    return (config.read_json(config.SNAPSHOT_PATH) or {}).get("missions") or []


def _reward(r: live_tower.Reward, lang: dict) -> dict[str, Any]:
    name, icon = CURRENCY.get(r.kind, (lang.get(f"la-{r.item_id}-name"), r.item_id))
    return {
        "kind": r.kind,
        "id": r.item_id,
        # None, not a guess, for a name the tables lack
        "name": name,
        "quantity": r.quantity,
        "icon": f"/itemicon/{icon}" if icon else None,
    }


def supported_jobs() -> list[str]:
    """The searches of the mode this server runs, by the last part of their route: a page offers
    only these."""
    from hbweb import router  # noqa: PLC0415 - the router imports this module

    return [name for name in ("run", "route", "chart") if f"/api/tower/{name}" in router.POST_ROUTES]


def _payload() -> dict[str, Any]:
    loaded = towers()
    if not loaded:
        return {
            "available": False,
            "route_boards": ["as_is", "plan"],
            "reason": "The Challenge Live data is not on this PC yet: restart holobuilder to get it.",
            "towers": [],
            "rules": [],
        }
    titles, singers = songs.song_labels()
    names = songs._character_names()
    levels = songs.chart_levels()
    notes = songs.note_counts()
    music = songs._music_by_id()
    lang = inventory.item_lang()
    missions = _missions()

    def song(music_id: str) -> dict[str, Any]:
        row = music.get(music_id) or {}
        charts = levels.get(music_id) or {}
        return {
            "music_id": music_id,
            "title": titles.get(music_id, music_id),
            "singer": singers.get(music_id) or "",
            "singer_type": songs.SINGER_TYPES.get(
                str(row.get("musicSingerType") or "").rpartition("_")[2], ""
            ),
            "characters": [str(c) for c in row.get("characterIds") or [] if c],
            "jacket": f"/jacket/{music_id}",
            "charts": [
                {
                    "difficulty": d,
                    "level": charts[d],
                    "notes": (notes.get(music_id) or {}).get(d),
                }
                for d in DIFFICULTIES
                if d in charts
            ],
        }

    used = {s for t in loaded for st in t.stages for s in st.song_ids}
    return {
        "available": True,
        "route_boards": ["as_is", "plan"],
        "jobs": supported_jobs(),
        "songs": {m: song(m) for m in sorted(used)},
        "towers": [
            {
                "id": t.id,
                "kind": t.kind,
                "start_ms": t.start_ms,
                "end_ms": t.end_ms or None,
                # what the account's own achievements count; null when they do not say
                "cleared": live_tower.cleared_stage(missions, t.id),
                "stages": [
                    {
                        "number": s.number,
                        "clear_score": s.clear_score,
                        "songs": list(s.song_ids),
                        "bonus_permil": s.bonus_permil,
                        "bonus_members": [
                            {"chr_id": c, "name": names.get(c, c), "icon": f"/chricon/{c}"}
                            for c in s.bonus_chr_ids
                        ],
                        "must_play": s.must_play,
                        "unit": {"s": s.unit_s, "a": s.unit_a, "b": s.unit_b},
                        "rewards": [_reward(r, lang) for r in s.rewards],
                    }
                    for s in t.stages
                ],
            }
            for t in loaded
        ],
        "rules": [{"id": r.id, "status": r.status, "text": r.text} for r in live_tower.RULES],
    }


def serve_tower(h: Handler) -> None:
    """`GET /api/tower`: every tower with its stages, the songs they use (by music id) and the
    stage the account has reached."""
    h.reply_json(200, _payload())


# ------------------------------------------------------------------ POST /api/tower/run


def _whole(body: Mapping, name: str, low: int, high: int) -> int | None:
    """`body[name]` as a whole number within the range, None when absent."""
    raw = body.get(name)
    if raw in (None, ""):
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, str)) or not str(raw).strip().isdigit():
        raise ValueError(f"{name} must be a whole number")
    if not low <= int(raw) <= high:
        raise ValueError(f"{name} must be {low} to {high}")
    return int(raw)


def _pick_tower(body: Mapping) -> live_tower.Tower:
    loaded = towers()
    if not loaded:
        raise ValueError("the Challenge Live data is not on this PC yet: restart holobuilder to get it")
    wanted = str(body.get("tower") or loaded[0].id)
    tower = next((t for t in loaded if t.id == wanted), None)
    if tower is None:
        raise ValueError(f"there is no tower {wanted!r}")
    return tower


def _pick_stage(body: Mapping) -> tuple[live_tower.Tower, live_tower.Stage]:
    """The stage asked for: by default the first tower's, and the one after the last it cleared."""
    tower = _pick_tower(body)
    number = _whole(body, "stage", 0, max(s.number for s in tower.stages))
    if number is not None:
        stage = tower.stage(number)
        if stage is None:
            raise ValueError(f"{tower.id} has no stage {number}")
        return tower, stage
    cleared = live_tower.cleared_stage(_missions(), tower.id)
    if cleared is None:
        raise ValueError("name the stage: the account does not say how many it has cleared")
    return tower, live_tower.next_stage(tower, cleared) or tower.stages[-1]


def _charts(stage: live_tower.Stage, body: Mapping, *, allow_empty: bool = False) -> dict[str, list[str]]:
    """`{song: its charts' keys ("<music>/<DIFFICULTY>"), hardest first}` of the stage's songs
    asked for, within the player's level. A song with no chart there is left out."""
    wanted = body.get("songs")
    if wanted not in (None, []) and not isinstance(wanted, list):
        raise ValueError("songs must be a list of music ids")
    chosen = [m for m in stage.song_ids if not wanted or m in {str(w) for w in wanted}]
    if not chosen and not allow_empty:
        raise ValueError("none of those songs is in the stage")
    cap = _whole(body, "max_level", 1, songs.MAX_LEVEL_CAP)
    levels = songs.chart_levels()
    out = {}
    for music_id in chosen:
        table = levels.get(music_id) or {}
        # the harder chart first; of two of one level, the one the game calls harder
        within = sorted(
            ((table[d], rank, d) for rank, d in enumerate(DIFFICULTIES) if d in table), reverse=True
        )
        keys = [f"{music_id}/{d}" for level, _rank, d in within if cap is None or level <= cap]
        if keys:
            out[music_id] = keys
    if not out and not allow_empty:
        raise ValueError(
            "no chart of these songs is on this PC" + (f" up to level {cap}" if cap is not None else "")
        )
    return out


def parse_run(body: Mapping, *, allow_empty_charts: bool = False) -> dict:
    """The options of a `POST /api/tower/run` body (ValueError on a bad one)."""
    import leaf_inputs  # noqa: PLC0415
    import ondemand  # noqa: PLC0415
    import tower_mode  # noqa: PLC0415

    if not isinstance(body, Mapping):
        raise ValueError("the body must be an object")
    tower, stage = _pick_stage(body)
    sort = str(body.get("sort") or "chance")
    if sort not in tower_mode.SORTS:
        raise ValueError(f"sort must be one of {', '.join(tower_mode.SORTS)}")
    chance = body.get("min_chance")
    if chance is None:
        chance = MIN_CHANCE
    if isinstance(chance, bool) or not isinstance(chance, (int, float)) or not 0 <= chance <= 1:
        raise ValueError("min_chance must be a number from 0 to 1")
    if body.get("multi") is True:
        raise ValueError("Challenge Live is played alone: there is no Multi Live run of it")
    basis_name = str(body.get("basis") or "account")
    if basis_name not in leaf_inputs.BASES:
        raise ValueError(f"basis must be one of {sorted(leaf_inputs.BASES)}")
    # the account as it is when the request states no levers
    levers = body.get("assumptions")
    if levers is not None and not isinstance(levers, Mapping):
        raise ValueError("assumptions must be an object")
    assumptions = (
        None if levers is None and basis_name != "account" else ondemand.parse_assumptions(levers or {})
    )
    bonus = stage.formation
    stated = {"permil": bonus[0], "chr_ids": list(bonus[1])} if bonus else None
    return {
        "tower": tower,
        "stage": stage,
        "charts": _charts(stage, body, allow_empty=allow_empty_charts),
        "min_chance": float(chance),
        "sort": sort,
        "top": _whole(body, "top", 1, 200) or tower_mode.ROWS,
        "basis": "account" if assumptions is not None else basis_name,
        "assumptions": assumptions,
        "filters": ondemand.parse_filters(body),
        # the stage's own bonus, whatever the body says
        "play": ondemand.parse_play({**body, "formation": stated}),
    }


def _shown(opts: Mapping) -> dict[str, Any]:
    """`opts` as a job answers them."""
    import ondemand  # noqa: PLC0415

    return {
        "tower": opts["tower"].id,
        "stage": opts["stage"].number,
        "songs": list(opts["charts"]),
        "charts": [key for keys in opts["charts"].values() for key in keys],
        "min_chance": opts["min_chance"],
        "sort": opts["sort"],
        "top": opts["top"],
        "basis": opts["basis"],
        "play": ondemand.play_payload(opts["play"]),
    }


def _start(h: Handler, parse, runner, shown, kind: str = "run") -> None:
    """Parse `h`'s body and start `runner` on it as a job of `kind` ("run", "route", "chart"). A
    chart's search is refused (409) while another tower job runs, and a stage's or a route's search
    stops the chart's that runs: it is the page's next answer, and the chart's belonged to the last."""
    try:
        opts = parse(h.read_json_body())
    except json.JSONDecodeError:
        h.reply_json(400, {"error": "the body is not valid JSON"})
        return
    except (TypeError, ValueError, KeyError) as exc:
        h.reply_json(400, {"error": str(exc.args[0] if exc.args else exc)})
        return
    account = about.account_stamp()
    with _RUNNING_LOCK:
        for ended in [k for k, (_kind, j) in _RUNNING.items() if j.done]:
            del _RUNNING[ended]
        if kind == "chart" and _RUNNING:
            h.reply_json(409, {"error": "another search is running; a chart is searched alone after it"})
            return
        for other, running in _RUNNING.values():
            if other == "chart":
                running.cancel.set()
        job = jobs.launch(runner, opts, "tower")
        _RUNNING[job.job_id] = (kind, job)
    h.reply_json(202, {"job_id": job.job_id, "account": account, "opts": shown(opts)})


def start_run(h: Handler) -> None:
    """Start a single-stage search."""
    _start(h, parse_run, run_job, _shown, "run")


def start_chart(h: Handler) -> None:
    """Start the search of one chart a stage's search left without a plan."""
    _start(h, parse_chart, chart_job, lambda opts: {**_shown(opts), "chart": opts["chart"]}, "chart")


def start_route(h: Handler) -> None:
    """Start a route search on the current account."""
    import tower_plan  # noqa: PLC0415

    _start(h, tower_plan.parse, tower_plan.run_job, tower_plan.shown, "route")


def run_job(job: jobs.Job, opts: Mapping, *, engine_for=None) -> None:
    """The job behind `POST /api/tower/run`. Events: `plan` -> `progress`, and `partial{payload}`
    after each step -> `result{payload}` -> `end`; or `cancelled` / `error` then `end` (the last
    `partial` stays the answer of a search cut short). `engine_for(opts)` replaces the engine."""
    _job(job, opts, "Search the stage's songs", _shown(opts), search_stage, engine_for)


def chart_job(job: jobs.Job, opts: Mapping, *, engine_for=None) -> None:
    """The job behind `POST /api/tower/chart`, with `run_job`'s events."""
    _job(
        job,
        opts,
        "Plan the boards for this chart",
        {**_shown(opts), "chart": opts["chart"]},
        search_chart,
        engine_for,
    )


def _job(job: jobs.Job, opts: Mapping, label: str, shown: Mapping, search, engine_for) -> None:
    import ondemand  # noqa: PLC0415
    import row_detail  # noqa: PLC0415
    from job_progress import JobProgress  # noqa: PLC0415

    emit = JobProgress(job.events.put)
    t0 = time.monotonic()

    def done() -> int:
        return round((time.monotonic() - t0) * 1000)

    try:
        emit(
            {
                "type": "plan",
                "stages": [{"id": "build", "label": "Load your account"}, {"id": "search", "label": label}],
                "opts": shown,
            }
        )
        emit({"type": "stage", "stage": "build", "state": "active"})
        with row_detail.one_reading():
            run = search(opts, emit, job.cancel, engine_for=engine_for)
            emit({"type": "result", "payload": run.payload(), "elapsed_ms": done()})
    except ondemand.Cancelled:
        emit({"type": "cancelled", "elapsed_ms": done()})
    except KeyError as exc:
        emit({"type": "error", "message": str(exc.args[0] if exc.args else exc)})
    except MissingInput as exc:  # its message names the file and what to run
        emit({"type": "error", "message": str(exc)})
    except Exception as exc:  # noqa: BLE001 -- every failure is an event, never a dead stream
        import traceback  # noqa: PLC0415

        print(traceback.format_exc(), flush=True)
        emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
    finally:
        job.done = True
        emit({"type": "end"})


def search_stage(opts: Mapping, emit, cancel, *, engine_for=None):
    """The search of one stage (`parse_run`'s options) as a `tower_mode.StageRun`: every candidate, its
    figures and what its plan leaves of the account.

    With board purchases, candidates for each song play on each chart's own plan and on the
    current boards. Both kinds of row belong to the same answer."""
    import tower_mode  # noqa: PLC0415
    import tower_plan  # noqa: PLC0415

    asked = opts["assumptions"]
    if engine_for is None:  # what the last engine needs, said before the first one searches
        jobs.require_search_inputs(opts["basis"], bool(getattr(asked, "materials", False)))
    run = tower_mode.StageRun(
        opts["tower"],
        opts["stage"],
        opts["min_chance"],
        opts["sort"],
        opts["top"],
        each_order=EACH_ORDER,
        priced=not getattr(opts["assumptions"], "infinite", False),
    )
    eng = (engine_for or _engine)(opts)
    try:
        emit({"type": "stage", "stage": "build", "state": "done"})
        emit({"type": "stage", "stage": "search", "state": "active"})
        current = as_they_are(asked) if getattr(asked, "replan", False) else None
        payload = tower_mode.run_stage(
            run,
            opts["charts"],
            opts["filters"],
            asked,
            engine=eng,
            emit=emit,
            cancel=cancel,
            current=current,
            current_engine=lambda: (engine_for or _engine)({**opts, "assumptions": current}),
        )
        if getattr(asked, "boards", None) == "as_is":
            tower_plan.remember(opts, getattr(eng, "key", None), payload["ranking"])
        elif current is not None:
            free = [row for row in run.ranked()[0] if row["assumptions"]["boards"] == "as_is"]
            tower_plan.remember({**opts, "assumptions": current}, getattr(eng, "key", None), free)
    finally:
        eng.release()
    return run


def parse_chart(body: Mapping) -> dict:
    """The options of a `POST /api/tower/chart` body: `parse_run`'s, the stage's search as it was
    asked, and `chart`, one of its charts (ValueError on a bad one)."""
    opts = parse_run(body)
    if not getattr(opts["assumptions"], "replan", False):
        raise ValueError("a chart is searched alone only with boards planned")
    key = str(body.get("chart") or "")
    if key not in {k for keys in opts["charts"].values() for k in keys}:
        raise ValueError(f"{key!r} is not a chart of this search")
    return {**opts, "chart": key}


def search_chart(opts: Mapping, emit, cancel, *, engine_for=None):
    """The search of `opts["chart"]` alone on planned boards (`parse_chart`'s options), on the engine
    of the stage's search: `tower_mode.run_chart`, whose `StageRun` holds that chart's rows only."""
    import tower_mode  # noqa: PLC0415

    run = tower_mode.StageRun(
        opts["tower"],
        opts["stage"],
        opts["min_chance"],
        opts["sort"],
        opts["top"],
        each_order=EACH_ORDER,
        priced=not getattr(opts["assumptions"], "infinite", False),
    )
    eng = (engine_for or _engine)(opts)
    try:
        emit({"type": "stage", "stage": "build", "state": "done"})
        emit({"type": "stage", "stage": "search", "state": "active"})
        tower_mode.run_chart(
            run,
            opts["chart"],
            opts["filters"],
            opts["assumptions"],
            engine=eng,
            emit=emit,
            cancel=cancel,
        )
    finally:
        eng.release()
    return run


def as_they_are(assumptions):
    """`assumptions` on the account's boards as they are: its cards' levers kept, the plan's gone."""
    import ondemand  # noqa: PLC0415

    cards = {k: getattr(assumptions, k) for k in ("level", "bloom", "sp_training", "keep_higher")}
    return dataclasses.replace(ondemand.Assumptions(), **cards)


def _engine(opts: Mapping):
    """The engine of the stage's charts, taken for this search (the caller releases it)."""
    import ondemand  # noqa: PLC0415

    assumptions, basis_name = opts["assumptions"], opts["basis"]
    jobs.require_search_inputs(basis_name, bool(getattr(assumptions, "materials", False)))

    def current() -> str | None:
        if assumptions is not None:
            return ondemand.account_key(ENGINE_DIFFICULTY)
        return ondemand.basis_key(basis_name, ENGINE_DIFFICULTY)

    return ondemand.engine(
        basis_name,
        ENGINE_DIFFICULTY,
        assumptions=assumptions,
        current_key=current,
        chart_keys=tuple(key for keys in opts["charts"].values() for key in keys),
        fixed_boards=opts.get("fixed_boards"),
        play=opts["play"],
        workers=basis.web_workers(),
    )
