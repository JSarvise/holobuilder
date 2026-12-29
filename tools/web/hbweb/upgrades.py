"""The Upgrades page's routes: `GET /api/upgrades?objectives=...&base=...[&team=JSON]` answers the
kept result for the account as it is now on that base and team (or the newest one kept of that base
and team, marked stale) with how to obtain each card; `POST /api/upgrades/run` starts the engine (`tools/upgrades/run.py`) as a child process and relays its
progress as a job (`GET /events/<id>`, `POST /cancel/<id>`).

The engine runs in its own process because it reads a changed collection per card from a private
state folder; this server never writes it. The result it keeps is read here.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

from hbuilder import paths
from hbuilder.domain.collection import caps_by_rarity_from_mapping, resolve_card_state
from hbuilder.errors import MissingInput
from hbweb import basis, config, jobs, songs

if str(paths.TOOLS) not in sys.path:
    sys.path.append(str(paths.TOOLS))
from upgrades import cache, obtain  # noqa: E402
from upgrades import team as myteam  # noqa: E402
from upgrades.run import MARK, parse_objectives  # noqa: E402

if TYPE_CHECKING:
    from hbweb.router import Handler

SCRIPT = paths.TOOLS / "upgrades" / "run.py"
MAXED_ENTRY = {"level": "max", "bloom": 5, "limit_break": "max"}  # a card on the maxed base
MAX_SONGS = 2  # songs besides In general
STOP_GRACE_S = 120.0  # a cancelled engine that has not stopped by then is ended

_RUN_LOCK = threading.Lock()
_RUNNING: dict[str, Any] = {}  # the one engine run: job, key, spec, stop (Event), last (event)
_FAILED: dict[str, dict] = {}  # per request key, the last run's failure; never on disk
FAILED_KEPT = 8


class BadRequest(ValueError):
    pass


def base_of(raw: object) -> str:
    """The request's base: `account` (the account as it is) or `maxed` (its cards maxed)."""
    base = str(raw or "account")
    if base not in cache.BASES:
        raise BadRequest(f"unknown base {base!r}")
    return base


def team_of(raw: object) -> dict | None:
    """The request's «My team» (`team.canonical`), every card one the account owns (the engine
    runs on the owned cards; a card tried as owned is not one); None for the best team."""
    try:
        team = myteam.canonical(raw)
    except myteam.TeamError as exc:
        raise BadRequest(str(exc)) from None
    if team is None:
        return None
    owned = cache.owned_ids(config.REPO_ROOT)
    missing = [c for c in [team["leader"], *myteam.given(team)] if c and c not in owned]
    if missing:
        raise BadRequest(f"team: not on the account: {', '.join(missing)}")
    return team


def objectives_of(spec: str) -> list[dict]:
    """The request's objectives (`SONG:DIFFICULTY[:expected|max]`, comma list): Every song and at
    most MAX_SONGS songs."""
    try:
        objectives = parse_objectives(spec, every_alias=True)
    except SystemExit as exc:
        raise BadRequest(str(exc)) from None
    if sum(1 for o in objectives if o["song"]) > MAX_SONGS:
        raise BadRequest(f"at most {MAX_SONGS} songs")
    return objectives


def options_of(body: Mapping, base: str) -> dict:
    try:
        # Keep the stated cap for the alternate-chart check even when the nominal
        # chart of every song is EXPERT.
        if body.get("max_level") not in (None, ""):
            songs.parse_max_level(body)
        settings = cache.request_settings(
            base=base,
            rank=body.get("rank", "mine"),
            focus=body.get("focus"),
            max_level=songs.stated_level(body),
        )
    except (basis.HttpError, ValueError) as exc:
        raise BadRequest(str(exc)) from None
    return {k: settings[k] for k in ("rank", "focus", "max_level")}


def summary(doc: Mapping) -> dict:
    """A kept result without the engine's raw figures (the page shows the evaluation)."""
    evaluation = doc.get("evaluation") or {}
    objectives = {
        k: dict(o, actions={a: {x: y for x, y in r.items() if x != "raw"} for a, r in o["actions"].items()})
        for k, o in (evaluation.get("objectives") or {}).items()
    }
    return {
        "key": doc.get("key"),
        **({"base": doc["base"]} if "base" in doc else {}),
        "created": doc.get("created"),
        "settings": doc.get("settings"),
        "minutes": doc.get("minutes"),
        "objectives": doc.get("objectives"),
        "new": doc.get("new"),
        "warnings": doc.get("warnings") or [],
        "not_scored": doc.get("not_scored") or {},
        "evaluation": {"objectives": objectives, "actions": evaluation.get("actions") or {}},
    }


def _card_rows(ids: set[str], base: str = "account") -> dict[str, dict]:
    """The faces of the cards a result shows: at the account's level and bloom, or on the maxed
    base at the level and bloom it scored them with (each rarity's cap, bloom 5)."""
    catalogue = config.read_json(config.REPO_ROOT / "data" / "cards.json") or {}
    rows = catalogue.get("cards") if isinstance(catalogue, dict) else catalogue
    collection = (config.read_json(config.COLLECTION_PATH) or {}).get("cards") or {}
    caps_raw = config.read_json(config.CAPS_PATH) if base == "maxed" else None
    caps = caps_by_rarity_from_mapping(caps_raw) if caps_raw else {}
    out: dict[str, dict] = {}
    for c in rows or []:
        cid = c.get("id")
        if cid not in ids:
            continue
        # a symbolic entry ("max") or an absent one has no level or bloom of its own to show
        entry = collection.get(cid)
        mine: dict = entry if isinstance(entry, dict) else {}
        if base == "maxed":
            # the catalogue writes the rarity as 5 or as "5★"; the caps are keyed by its digit
            rarity = "".join(ch for ch in str(c.get("rarity")) if ch.isdigit())
            st = resolve_card_state(cid, MAXED_ENTRY, None, caps.get(rarity))
            mine = {"level": st.level, "bloom": st.bloom}
        out[cid] = {
            "id": cid,
            "member": c.get("member"),
            "title": c.get("title"),
            "type": c.get("type"),
            "rarity": c.get("rarity"),
            "level": mine.get("level"),
            "bloom": mine.get("bloom"),
        }
    return out


def _ids_of(doc: Mapping) -> set[str]:
    ids: set[str] = set(doc.get("new") or [])
    for o in (doc.get("evaluation") or {}).get("objectives", {}).values():
        # the teams an action shows: its own, or the leader team the board plan did not confirm
        teams = [a.get(k) for a in o["actions"].values() for k in ("team", "leader_team")]
        for team in [o.get("base_team"), *teams]:
            if team:
                ids.add(team[0])
                ids.update(team[1])
        for action in o["actions"].values():
            if action.get("unit") == "rating":
                for song in action["songs"]:
                    for side in ("before", "after"):
                        ids.update([song[side]["leader"], *song[side]["members"]])
                    donor = song.get("connect") or {}
                    ids.update(x for x in (donor.get("board_card"), donor.get("displaced")) if x)
            connect = action.get("connect") or {}
            ids.update(x for x in (connect.get("board_card"), connect.get("displaced")) if x)
            for field in ("before", "after"):
                roster = action.get(field)
                if roster:
                    ids.update([roster["leader"], *roster["members"]])
        # a failed action kept before failures named their card has none
        ids.update(a["card"] for a in o["actions"].values() if a.get("card"))
    return ids


FACES_MAX = 300  # the cards a run can confirm: every new card and every bloom of the account


def _faces_of(query: Mapping) -> set[str]:
    """`faces=ID,ID,...`: card ids whose faces the page wants (ill-formed ones are left out)."""
    raw = ",".join(query.get("faces") or [])
    return set([c for c in raw.split(",") if myteam.CARD_ID.match(c)][:FACES_MAX])


def obtaining(ids: set[str], now: float) -> dict:
    """Per card, its origin now, its ways to pull it on the banners open now, and the last banner
    that featured it (closed by now), and how a bloom of it is obtained; with the time of the gacha sync they come from."""
    gacha = config.REPO_ROOT / "data" / "gacha"
    orig = obtain.origins(gacha, now)
    last = obtain.last_featured(gacha, now)
    out: dict = {}
    for cid in ids:
        origin, best = obtain.origin_of(cid, orig)
        out[cid] = {
            "origin": origin,
            "best": best,
            "ways": orig["cards"].get(cid) or [],
            "last": last.get(cid),
            "bloom": obtain.bloom_of(cid, orig),
        }
    return {"instant": orig.get("instant"), "sync": orig.get("sync"), "cards": out}


def event_bonus(ids: set[str]) -> dict | None:
    """The open event's name and its bonus per card of `ids` (‰, the highest of its rows), as
    `GET /api/event` reads them; None when no event is open or its bonuses are not refreshed."""
    import event_mode  # noqa: PLC0415

    try:
        _raw, event, _keys = event_mode.load_event_bundle(config.EVENT_BONUS_PATH, None)
    except (OSError, ValueError, KeyError, event_mode.mar.SchemaError):
        return None
    cards: dict[str, int] = {}
    for rows in event.rows_by_channel.values():
        for row in rows:
            if row.card_id in ids:
                cards[row.card_id] = max(cards.get(row.card_id, 0), row.permil)
    return {"name": event.name, "cards": cards}


def holomem_ranks() -> dict | None:
    """Per holomem, its Holomem Rank now and the board points that rank grants, read as the
    Achievements page reads them (the account's EXP, the master's `CharacterLevel` of her group),
    and the points of the top rank: the rank and the bar under each card of a team when the result
    carries no rank of its own. None when the account or the tables are not there."""
    from hbweb import achievements  # noqa: PLC0415

    snapshot = config.read_json(config.SNAPSHOT_PATH)
    chars, levels = achievements.table("Character"), achievements.table("CharacterLevel")
    if not isinstance(snapshot, dict) or not chars or not levels:
        return None
    groups: dict[str, list[Mapping]] = {}
    for r in levels:
        d = r.get("data") or {}
        groups.setdefault(str(d.get("groupId")), []).append(d)
    group_of = {str(r.get("id")): str((r.get("data") or {}).get("characterLevelGroupId")) for r in chars}
    out: dict[str, dict] = {}
    top = 0
    for c in snapshot.get("characters") or []:
        cid = str(c.get("character_id"))
        rows = groups.get(group_of.get(cid, ""))
        if not rows:
            continue
        lv = achievements.Levels(rows)
        rank = lv.rank(int(c.get("exp") or 0))
        out[cid] = {"rank": rank, "points": lv.points.get(rank, 0)}
        top = max(top, max(lv.points.values(), default=0))
    return {"holomems": out, "top_points": top} if out else None


def _ranks_or_none() -> dict | None:
    try:
        return holomem_ranks()
    except (OSError, ValueError, TypeError, KeyError):  # a torn export costs the ranks, not the page
        return None


def serve(h: Handler) -> None:
    """`GET /api/upgrades?objectives=SPEC`: the result for the account as it is now, or `null`
    with the newest kept one as `stale`; the cards' faces and how to obtain them."""
    query = parse_qs(urlparse(h.path).query)
    try:
        objectives = objectives_of((query.get("objectives") or ["every:EXPERT"])[0])
        base = base_of((query.get("base") or ["account"])[0])
        options = options_of({k: v[0] for k, v in query.items()}, base)
        team = team_of(next(iter(query.get("team") or []), None))
        if team and "holomem" in objectives[0]:
            raise BadRequest("Holomem Rating uses Best team")
    except BadRequest as exc:
        h.reply_json(400, {"error": str(exc)})
        return
    settings = cache.request_settings(base=base, team=team, **options)
    key = cache.key(objectives, settings, config.REPO_ROOT)
    doc = cache.read(key, config.REPO_ROOT) or cache.focused(objectives, settings, key, config.REPO_ROOT)
    stale = None
    if doc is None:
        # of this team: a «My team» result is no stale answer for the best team, nor the reverse
        newest = cache.latest(config.REPO_ROOT, base=base, **({"team": team} if team is not None else {}))
        stale = summary(newest) if newest else None
    shown = summary(doc) if doc else stale
    ids = _ids_of(shown) if shown else set()
    # the cards of the rows a run has confirmed so far, which the page asks for by id
    ids.update(_faces_of(query))
    if team is not None:  # «My team» is drawn before any result of it is kept
        ids.update(c for c in [team["leader"], *team["members"]] if c)
    running = running_state()
    if running and running.get("partial"):
        if running["key"] == key:
            ids.update(_ids_of_rows(running["partial"]))
        else:  # a run of another request: its rows are no answer for this one
            running["partial"] = None
    if running and running["key"] != key:
        running["charts"] = []
    with _RUN_LOCK:
        failed = None if doc else _FAILED.get(key)
    if failed and failed.get("payload"):
        ids.update(_ids_of_rows(failed["payload"].get("evaluation") or {}))
    titles = songs.song_titles()
    music = {o["song"] for o in (shown or {}).get("objectives") or []}
    for obj in (shown or {}).get("evaluation", {}).get("objectives", {}).values():
        if obj.get("unit") == "rating":
            music.update(s["song"] for row in obj["actions"].values() for s in row["songs"])
    h.reply_json(
        200,
        {
            "key": key,
            "base": base,
            **options,
            "team": team,
            "objectives": objectives,
            "result": summary(doc) if doc else None,
            "stale": stale,
            "running": running,
            "failed": failed,
            "cards": _card_rows(ids, base),
            "obtain": obtaining(ids, time.time()),
            "event": event_bonus(ids),
            "ranks": _ranks_or_none(),
            "titles": {mid: titles.get(mid, mid) for mid in sorted(music)},
        },
    )


BASE_FIELDS = ("base", "base_served", "base_team", "free_pct")


def absorb(live: dict | None, part: Mapping, provisional: bool) -> dict:
    """The rows a run has sent so far (`live`) with one more event's (`part`, a `progress` event's
    `provisional` or `confirmed`), by objective and action, as the page gathers them (`absorb` in
    up-model.js): a confirmed row replaces its whole row, an estimate never replaces a confirmed
    one, and an action a confirmed event names without a row leaves the list. The base of an
    objective is an estimate until a plan or its opening states the wallet base."""
    out = live if live is not None else {"objectives": {}, "actions": {}}
    objs = list((part.get("objectives") or {}).items())
    for k, o in objs:
        have = out["objectives"].get(k)
        if have is None:
            have = out["objectives"][k] = {**o, "actions": {}, "base_est": provisional}
        elif not provisional or have.get("base_est"):
            have.update({f: o[f] for f in BASE_FIELDS if o.get(f) is not None})
        if o.get("base") is not None and (
            not provisional or any(r.get("checked") == "opening" for r in o.get("actions", {}).values())
        ):
            have["base_est"] = False
        for name, row in (o.get("actions") or {}).items():
            status = row.get("status") or ("provisional" if provisional else "confirmed")
            if status == "provisional" and (have["actions"].get(name) or {}).get("status") == "confirmed":
                continue
            have["actions"][name] = {**row, "status": status}
    for name, act in (part.get("actions") or {}).items():
        out["actions"][name] = act
        if provisional:
            continue
        for k, o in objs:
            if name not in (o.get("actions") or {}):
                out["objectives"][k]["actions"].pop(name, None)
        if objs and not any(name in o["actions"] for o in out["objectives"].values()):
            del out["actions"][name]
    return out


def _ids_of_rows(evaluation: Mapping) -> set[str]:
    """The cards of gathered rows (a run's so far, a failed run's confirmed ones): their own and
    their teams'. Rows still arriving may lack a field: what can be read is."""
    ids = {a["card"] for a in (evaluation.get("actions") or {}).values() if a.get("card")}
    try:
        ids |= _ids_of({"evaluation": evaluation})
    except (KeyError, TypeError, IndexError):
        pass
    return ids


def running_state() -> dict | None:
    """The run in progress: its job id while its event stream can still be opened (`job`, else None:
    the page asks again for the progress), its id to cancel it by (`job_id`), its key, objectives,
    last progress event, the seconds since it began (`elapsed_s`) and the rows it has sent so far
    (`partial`, in the shape of `evaluation`: a page that opens or reloads mid-run draws them), with
    the songs a Holomem Rating run has scored its base team on (`charts`). `confirm` names the action when the run is the
    confirmation of one row of a kept result: it gathers no rows, the kept result is the list.
    In memory only."""
    with _RUN_LOCK:
        job = _RUNNING.get("job")
        if job is None or job.done:
            return None
        with jobs.JOBS_LOCK:
            streamable = job.job_id in jobs.JOBS and not job.streamed
        return {
            "job": job.job_id if streamable else None,
            "job_id": job.job_id,
            "key": _RUNNING["key"],
            **_RUNNING.get("options", {}),
            "base": _RUNNING.get("base", "account"),
            "team": _RUNNING.get("team"),
            "objectives": _RUNNING["spec"],
            "elapsed_s": round(time.monotonic() - _RUNNING["began"], 1),
            "progress": _aged(_RUNNING.get("last"), _RUNNING.get("last_at")),
            "partial": copy.deepcopy(_RUNNING.get("partial")),
            "charts": list(_RUNNING.get("charts") or []),
            "confirm": _RUNNING.get("confirm"),
        }


def _aged(event: dict | None, at: float | None) -> dict | None:
    """The last progress event with `age_s`, the seconds since it arrived: its `eta_s` is that
    much smaller now."""
    if event is None or at is None:
        return event
    return {**event, "age_s": round(max(0.0, time.monotonic() - at), 1)}


def start(h: Handler) -> None:
    """`POST /api/upgrades/run {objectives: SPEC, base?, team?}`: start the engine for the account as
    it is (on «My team» when `team` is given: `team_of`); answers the job id. One run at a time: while one runs, it is answered (`already`) and the page
    follows it. The run belongs to the server: a page that closes leaves it running; only `POST
    /api/upgrades/cancel` (or the server's end) stops it."""
    body = h.body_or_empty()
    if not isinstance(body, dict):
        body = {}
    try:
        spec = str(body.get("objectives") or "every:EXPERT")
        objectives = objectives_of(spec)
        base = base_of(body.get("base"))
        options = options_of(body, base)
        team = team_of(body.get("team"))
        if team and "holomem" in objectives[0]:
            raise BadRequest("Holomem Rating uses Best team")
    except BadRequest as exc:
        h.reply_json(400, {"error": str(exc)})
        return
    settings = cache.request_settings(base=base, team=team, **options)
    key = cache.key(objectives, settings, config.REPO_ROOT)
    confirm = body.get("confirm")
    if "confirm" in body:
        if not isinstance(confirm, str) or not confirm:
            h.reply_json(400, {"error": "Choose one action to confirm"})
            return
        if body.get("key") != key or not cache.confirmable(
            key, objectives, settings, confirm, config.REPO_ROOT
        ):
            h.reply_json(409, {"error": "This estimate is no longer available. Reload the result."})
            return
    with _RUN_LOCK:
        running = _RUNNING.get("job")
        if running is not None and not running.done:
            h.reply_json(200, {"job_id": running.job_id, "key": _RUNNING["key"], "already": True})
            return
        spec = ",".join(o["key"].replace("/", ":") for o in objectives)
        stop = threading.Event()
        _RUNNING.clear()
        _RUNNING.update(
            key=key, spec=spec, base=base, team=team, options=options, stop=stop, last=None, confirm=confirm
        )
        _RUNNING["began"] = time.monotonic()
        _FAILED.pop(key, None)  # a new run of the request: its last failure is no longer the news
        job = jobs.launch(
            run_job,
            {
                "objectives": spec,
                "key": key,
                "base": base,
                "team": team,
                "options": options,
                "stop": stop,
                "confirm": confirm,
            },
            "upgrades",
        )
        _RUNNING["job"] = job
    h.reply_json(200, {"job_id": job.job_id, "key": key})


def cancel(h: Handler) -> None:
    """`POST /api/upgrades/cancel {job_id}`: stop the run in progress, if it is the one named (a
    page showing a run that has ended must not stop the next one)."""
    body = h.body_or_empty()
    named = body.get("job_id") if isinstance(body, dict) else None
    with _RUN_LOCK:
        job, stop = _RUNNING.get("job"), _RUNNING.get("stop")
        if job is None or job.done or stop is None or named != job.job_id:
            h.reply_json(200, {"cancelling": False})
            return
        stop.set()
    h.reply_json(200, {"cancelling": True, "job_id": job.job_id})


def command(
    spec: str,
    key: str,
    base: str = "account",
    team: dict | None = None,
    *,
    rank: str = "mine",
    focus: str | None = None,
    max_level: int | None = None,
    confirm: str | None = None,
) -> list[str]:
    """The engine's command line: it answers `key` (the account as the run was asked), or says
    the account changed."""
    return [
        sys.executable,
        "-u",
        str(SCRIPT),
        "--stdin-cancel",
        "--objectives",
        spec,
        "--base",
        base,
        "--rank",
        rank,
        *(["--focus", focus] if focus else []),
        *(["--max-level", str(max_level)] if max_level is not None else []),
        "--key",
        key,
        *(["--confirm", confirm] if confirm else []),
        *(["--team", json.dumps(team, sort_keys=True)] if team is not None else []),
    ]


def _note(job: jobs.Job, event: dict, key: str | None = None) -> None:
    """Keep, in memory only, what a page that opens later needs: the last progress event, the rows
    gathered so far, the songs a Holomem Rating run has scored its base team on (`chart` of a
    progress event, each chart once) and, per request key, the last failure (an `error` event
    whole, with the confirmed rows of a run that failed in part). The confirmation of one row
    gathers none: its row belongs in the kept result, which stays the list."""
    with _RUN_LOCK:
        if event.get("type") == "error" and key:
            _FAILED.pop(key, None)
            _FAILED[key] = {**event, "at": time.time()}
            while len(_FAILED) > FAILED_KEPT:
                del _FAILED[next(iter(_FAILED))]
        if _RUNNING.get("job") is job:
            _RUNNING["last"] = event
            # when it arrived, on this process's clock: the engine's own clock need not agree
            # with the page's or with this one
            _RUNNING["last_at"] = time.monotonic()
            if event.get("type") != "progress":
                return
            chart = event.get("chart")
            if isinstance(chart, dict) and chart.get("song"):
                same = (chart["song"], chart.get("difficulty"))
                charts = _RUNNING.setdefault("charts", [])
                charts[:] = [c for c in charts if (c["song"], c.get("difficulty")) != same] + [chart]
            if _RUNNING.get("confirm"):
                return
            for field in ("provisional", "confirmed"):
                if event.get(field):
                    _RUNNING["partial"] = absorb(
                        _RUNNING.get("partial"), event[field], field == "provisional"
                    )


def run_job(job: jobs.Job, opts: Mapping, *, argv: list[str] | None = None) -> None:
    """The job behind `POST /api/upgrades/run`: the engine's `@@` events relayed (`plan`,
    `progress`), then `result{payload}` -> `end`; or `cancelled` / `error` then `end`. The engine
    stops on `opts["stop"]` (the page's Cancel), never on the closing of a page's stream; with its
    stdin closed when this server ends, it stops too. `argv` replaces the engine's command line
    (tests)."""
    t0 = time.monotonic()
    stop: threading.Event = opts.get("stop") or threading.Event()
    ended = False

    def emit(event: dict) -> None:
        job.events.put(event)
        _note(job, event, str(opts["key"]) if opts.get("key") else None)

    try:
        if argv is None and not opts.get("confirm") and (opts.get("options") or {}).get("focus"):
            settings = cache.request_settings(
                base=str(opts.get("base") or "account"), team=opts.get("team"), **opts["options"]
            )
            doc = cache.read(str(opts["key"]), config.REPO_ROOT) or cache.focused(
                objectives_of(str(opts["objectives"])), settings, str(opts["key"]), config.REPO_ROOT
            )
            if doc is not None:
                emit(
                    {"type": "cancelled"}
                    if stop.is_set()
                    else {"type": "result", "key": doc["key"], "payload": summary(doc), "elapsed_ms": _ms(t0)}
                )
                job.done = True
                emit({"type": "end"})
                return
        if argv is None:
            jobs.require_search_inputs(str(opts.get("base") or "account"), materials=True)
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        env.pop("HB_STATE_DIR", None)  # the engine makes its own private one
        process = subprocess.Popen(  # noqa: S603
            argv
            or command(
                str(opts["objectives"]),
                str(opts["key"]),
                str(opts.get("base") or "account"),
                opts.get("team"),
                confirm=opts.get("confirm"),
                **opts.get("options", {}),
            ),
            cwd=str(config.REPO_ROOT),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            encoding="utf-8",
            errors="replace",
        )
    except MissingInput as exc:
        emit({"type": "error", "message": str(exc)})
        job.done = True
        emit({"type": "end"})
        return
    except (OSError, ValueError, KeyError) as exc:
        emit({"type": "error", "message": f"could not start the engine: {exc}"})
        job.done = True
        emit({"type": "end"})
        return
    threading.Thread(
        target=_stopper, args=(stop, process), name=f"upgrades-stop-{job.job_id[:8]}", daemon=True
    ).start()
    try:
        assert process.stdout is not None
        for line in process.stdout:
            if not line.startswith(MARK):
                _echo(line)
                continue
            try:
                event = json.loads(line[len(MARK) :])
            except ValueError:
                continue
            kind = event.get("type")
            if kind == "done" and opts.get("key") and event.get("key") != opts["key"]:
                emit(
                    {
                        "type": "error",
                        "message": "the account changed while the run went on: run it again",
                        "elapsed_ms": _ms(t0),
                    }
                )
                ended = True
            elif kind == "done":
                doc = cache.read(str(event.get("key")), config.REPO_ROOT)
                payload = summary(doc) if doc else None
                emit({"type": "result", "key": event.get("key"), "payload": payload, "elapsed_ms": _ms(t0)})
                ended = True
            elif kind in ("cancelled", "error"):
                emit({**event, "elapsed_ms": _ms(t0)})
                ended = True
            else:
                emit(event)
        code = process.wait()
        if not ended:
            if stop.is_set():
                emit({"type": "cancelled", "elapsed_ms": _ms(t0)})
            else:
                emit({"type": "error", "message": f"the engine stopped (exit {code})"})
    except Exception as exc:  # noqa: BLE001 -- every failure is an event, never a dead stream
        emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
        process.kill()
    finally:
        job.done = True
        emit({"type": "end"})


def _stopper(stop: threading.Event, process: subprocess.Popen) -> None:
    """On cancel: ask the engine to stop (a `cancel` line), and end it if it has not stopped within
    STOP_GRACE_S."""
    while not stop.wait(1.0):
        if process.poll() is not None:
            return
    try:
        assert process.stdin is not None
        process.stdin.write("cancel\n")
        process.stdin.flush()
        process.stdin.close()
    except (OSError, ValueError):
        pass
    try:
        process.wait(timeout=STOP_GRACE_S)
    except subprocess.TimeoutExpired:
        process.kill()


def _echo(line: str) -> None:
    try:
        print(f"  [upgrades] {line.rstrip()}", flush=True)
    except UnicodeEncodeError:
        print(f"  [upgrades] {line.rstrip().encode('ascii', 'replace').decode('ascii')}", flush=True)


def _ms(t0: float) -> int:
    return round((time.monotonic() - t0) * 1000)
