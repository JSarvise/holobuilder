"""Run the Upgrades engine on this checkout's account and keep the result (`cache`).

    python tools/upgrades/run.py [--objectives LIST] [--out FILE] [options]

`--objectives` is a comma list of `SONG:DIFFICULTY[:expected|max]` (`general` = In general), by
default In general at EXPERT by the expectation. `every:EXPERT` selects Every song, using the
Optimizer's chart choice and `--max-level`. `--focus` filters the winning teams. `--rank`
selects current grants, the estimated training ceiling or the level-50 grant. `--base` is `account` (the account as it is, the
default) or `maxed` (its cards at level and bloom Max, boards at Max Holomem Board Pt with unlimited
materials: no bloom is an action there). `--team JSON` is «My team» (`team.canonical`: `{"leader":
id|null, "members": [id|null x5], "locked": [slot...]}`, slot 0 the leader, 1-5 the members): every
objective is computed on that team. The result goes to the cache folder under its key
(`cache.key`), or to `--out`.

The process never writes the account: the engine reads a private copy of the state folder
(`HB_STATE_DIR`, made here in a temporary folder and removed at the end) that holds the collection
without trial cards; the materials plan of each card reads the card's collection there. Progress
goes to stdout as lines `@@ {json}`. With `--stdin-cancel` a line `cancel` (or the end of stdin)
stops the run; the exit code is then 2.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import Iterator
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
MARK = "@@ "
WORK_PREFIX = "hb_upgrades_"
STALE_WORK_S = 6 * 3600  # a work folder this old belongs to a run that was ended from outside
STDIN_POLL_S = 0.5  # how often the cancel watcher looks at stdin on Windows
# stdin closed without a "cancel" line: the server that started this process is gone. A run that
# has not stopped on its own by then ends here (its workers end with it: `die_with_this_process`)
PARENT_GONE_GRACE_S = 120.0
_JOB: list[int] = []  # the handle of this process's job object, held while it runs
DIFFICULTIES = ("EXPERT", "HARD")
OBJECTIVES = ("expected", "max")


def emit(event: dict) -> None:
    print(MARK + json.dumps(event), flush=True)


def parse_objectives(spec: str, *, every_alias: bool = False) -> list[dict]:
    out: list[dict] = []
    for item in [x for x in spec.split(",") if x.strip()]:
        song, _, rest = item.strip().partition(":")
        diff, _, objective = rest.partition(":")
        if song == "rating":
            objective = (objective or "max").lower()
            if not re.fullmatch(r"chr-[0-9]{5}", diff) or objective not in OBJECTIVES:
                raise SystemExit("use rating:chr-XXXXX[:max|expected]")
            out.append(
                dict(
                    song="",
                    difficulty="RATING",
                    holomem=diff,
                    objective=objective,
                    key=f"rating/{diff}/{objective}",
                )
            )
            continue
        diff = (diff or "EXPERT").upper()
        objective = (objective or "expected").lower()
        if diff not in DIFFICULTIES:
            raise SystemExit(f"unknown difficulty in {item!r}")
        if objective not in OBJECTIVES:
            raise SystemExit(f"unknown objective in {item!r}")
        name = song or "general"
        if name == "every" or (every_alias and name == "general"):
            name, diff = "every", "EXPERT"
        song = "" if name in ("every", "general") else name
        o = {"song": song, "difficulty": diff, "objective": objective}
        o["key"] = f"{name}/{diff}/{objective}"
        if o not in out:
            out.append(o)
    if not out:
        raise SystemExit("no objective")
    if len(out) > 1 and any("holomem" in o for o in out):
        raise SystemExit("choose a single Holomem Rating")
    return out


def private_state(work: Path, repo: Path) -> tuple[Path, dict]:
    """The private state folder: the collection the engine runs on, nothing else (the user's
    state folder also holds credentials). Never the user's own folder. -> (the folder, the
    collection copied into it): the run's key is of that copy."""
    from upgrades import cache  # noqa: PLC0415

    state = work / "state"
    state.mkdir(parents=True)
    if state.resolve() == (repo / "state").resolve():
        raise SystemExit("the private state folder cannot be the checkout's")
    data = (repo / "state" / "collection.json").read_bytes()
    raw = json.loads(data)
    doc = cache.collection_document(raw, cache.owned_ids(repo))
    if doc != dict(raw, trial=raw.get("trial") or []):
        data = json.dumps(doc, indent=1).encode("utf-8")
    # with nothing left out, the user's own bytes: a board plan kept by the Optimizer is of the very
    # files this run reads, and serves it (`materials_plan._plan_stamp`)
    (state / "collection.json").write_bytes(data)
    return state, doc


def die_with_this_process() -> bool:
    """On Windows, this process and every process it starts from now on (the search workers) go
    into a job object that ends them all when this process ends, however it ends (killed by the
    app or by a cancel past its grace). False where there is none (other platforms, or Windows
    refused it)."""
    if os.name != "nt" or _JOB:
        return bool(_JOB)
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    class _Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _Extended(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _Basic),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]  # Windows only
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return False
    info = _Extended()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    extended_limits = 9  # JobObjectExtendedLimitInformation
    if not kernel32.SetInformationJobObject(job, extended_limits, ctypes.byref(info), ctypes.sizeof(info)):
        return False
    if not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()):
        return False
    _JOB.append(job)  # never closed here: the system closes it, and ends the job, with this process
    return True


def sweep(parent: Path, now: float) -> None:
    """Remove the work folders runs ended from outside left behind (their `finally` never ran)."""
    for old in parent.glob(WORK_PREFIX + "*"):
        try:
            if old.is_dir() and now - old.stat().st_mtime > STALE_WORK_S:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            continue


def _lines_blocking() -> Iterator[str]:
    yield from sys.stdin


def _lines_polled(poll_s: float = STDIN_POLL_S) -> Iterator[str]:
    """stdin's lines without a pending read. On Windows a synchronous read waiting on the pipe
    holds the pipe's file object, and every worker the pool starts afterwards stalls in its
    start-up until that read returns: polling `PeekNamedPipe` leaves the pipe free. Windows only."""
    if sys.platform != "win32":
        raise OSError("no PeekNamedPipe here")
    import _winapi  # noqa: PLC0415
    import msvcrt  # noqa: PLC0415

    handle = msvcrt.get_osfhandle(sys.stdin.fileno())
    pending = b""
    while True:
        available = _winapi.PeekNamedPipe(handle, 0)[0]  # BrokenPipeError when the writer closes
        assert isinstance(available, int)  # with no bytes asked for it answers only the counts
        if not available:
            time.sleep(poll_s)
            continue
        pending += _winapi.ReadFile(handle, available, 0)[0]
        *lines, pending = pending.split(b"\n")
        for line in lines:
            yield line.decode("utf-8", "replace")


def stdin_cancel(cancel: threading.Event) -> None:
    """Set `cancel` when the parent writes "cancel" or closes stdin (it exited). Either way the
    run is to stop: past PARENT_GONE_GRACE_S this process ends, stopped or not. The server ends a
    cancelled run that has not stopped within its own grace too, but that deadline goes with the
    server (the app closed right after a Cancel); this one stays with the engine."""
    lines = _lines_polled if sys.platform == "win32" else _lines_blocking

    def watch() -> None:
        try:
            for line in lines():
                if line.strip() == "cancel":
                    break
        except (OSError, ValueError):
            pass
        cancel.set()
        time.sleep(PARENT_GONE_GRACE_S)
        os._exit(2)

    threading.Thread(target=watch, name="stdin-cancel", daemon=True).start()


def not_scored(raw: dict) -> dict[str, str]:
    """The actions of a run left without a figure and why, each once whatever the difficulties."""
    return {
        n: why for rd in raw["difficulties"].values() for n, why in (rd.get("not_evaluable") or {}).items()
    }


def warnings_of(raw: dict) -> list[str]:
    """Every failure of a run, for the page: the catalogue records the loader left out, the
    actions not scored and why, an account Power-Up the collection cannot derive, a variant's
    failure, the plan's, and each card's plan. What a Rating's screen settled on the base team is
    no failure: its count stays in the raw result (`rating_screened`)."""
    out: list[str] = []
    skipped = raw.get("catalogue_skipped") or []
    if skipped:
        out.append(f"catalogue: {len(skipped)} cards not loaded: {', '.join(skipped)}")
    for d, rd in raw["difficulties"].items():
        if not raw.get("fixed_power_up") and "power_up" in rd and rd["power_up"] is None:
            out.append(f"{d}: the account's Power-Up is not derivable (a card's level is not stated)")
        out += [f"{d} {n}: not scored: {why}" for n, why in (rd.get("not_evaluable") or {}).items()]
        out += [f"{d} {n}: {r['error']}" for n, r in (rd.get("variants") or {}).items() if "error" in r]
        plan = rd.get("plan") or {}
        if plan.get("error"):
            out.append(f"{d}: plan: {plan['error']}")
        out += [f"{d} plan {n}: {e}" for n, e in ((plan.get("cards") or {}).get("errors") or {}).items()]
    if raw.get("rank_warning"):
        out.append(raw["rank_warning"])
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument(
        "--objectives", default="general:EXPERT", help="SONG:DIFFICULTY[:expected|max], comma list"
    )
    ap.add_argument("--out", type=Path, default=None, help="write the result here (default: the cache)")
    ap.add_argument("--cards", default=None, help="only these new cards (ids, comma separated)")
    ap.add_argument("--blooms", default=None, help="only these blooms (ids); 'no' for none")
    ap.add_argument(
        "--base",
        choices=("account", "maxed"),
        default="account",
        help="the account as it is, or its cards maxed",
    )
    ap.add_argument("--rank", choices=("mine", "reachable", "all50"), default="mine")
    ap.add_argument("--focus", choices=("performance", "sense", "tech"))
    ap.add_argument("--max-level", type=int, help="Every song level cap (Any: 40)")
    ap.add_argument("--limit", type=int, default=None, help="at most N new cards and N blooms")
    ap.add_argument("--no-plan", action="store_true", help="skip the materials plan for diagnostic screens")
    ap.add_argument("--python", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--concurrency", type=int, default=None)
    ap.add_argument("--recycle-every", type=int, default=None)
    ap.add_argument("--work", type=Path, default=None, help="temporary folder (default: a new one)")
    ap.add_argument("--keep-work", action="store_true")
    ap.add_argument("--stdin-cancel", action="store_true", help="stop on a 'cancel' line or the end of stdin")
    ap.add_argument("--key", default=None, help="the key the caller expects (its inputs as it asked)")
    ap.add_argument("--confirm", help="complete one estimate in the saved result for this key")
    ap.add_argument("--fresh", action="store_true", help="compute every objective (no held slice is read)")
    ap.add_argument("--team", default=None, help='«My team»: {"leader", "members", "locked"} as JSON')
    a = ap.parse_args(argv)
    objectives = parse_objectives(a.objectives)
    if a.max_level is not None and not 1 <= a.max_level <= 99:
        ap.error("--max-level must be 1..99")
    if a.base == "maxed" and a.blooms not in (None, "no"):
        ap.error("--blooms: on the maxed base every card already has its every bloom")

    t_start = time.time()
    parent = a.work.resolve() if a.work else Path(tempfile.gettempdir())
    sweep(parent, t_start)
    # the package by its name (`upgrades.engine`), never its modules as top-level names
    sys.path[:] = [p for p in sys.path if not p or Path(p).resolve() != HERE]
    sys.path[:0] = [str(REPO / p) for p in ("src", "tools", "tools/web", "tools/refresh")]
    from upgrades import team as myteam  # noqa: PLC0415

    try:
        a.team = myteam.canonical(a.team)
        if a.team and "holomem" in objectives[0]:
            ap.error("Holomem Rating uses Best team")
    except myteam.TeamError as exc:
        ap.error(str(exc))
    work = Path(tempfile.mkdtemp(prefix=WORK_PREFIX, dir=parent)).resolve()
    try:
        state, copied = private_state(work, REPO)
        # before anything reads the paths: this process and its workers read the private state
        os.environ["HB_STATE_DIR"] = str(state)
        return _run(a, objectives, work, t_start, copied)
    finally:
        if not a.keep_work:
            shutil.rmtree(work, ignore_errors=True)


def _run(a: argparse.Namespace, objectives: list[dict], work: Path, t_start: float, copied: dict) -> int:
    from hbuilder.solver.parallel import lower_priority, one_blas_thread  # noqa: PLC0415

    one_blas_thread()
    # the app's "Low priority" when it is set, as for the server and the Optimizer's workers
    lower_priority()
    if not die_with_this_process() and os.name == "nt":
        print(
            "no job object for this run: if it is ended from outside, its workers may outlive it",
            file=sys.stderr,
        )
    from hbuilder import paths  # noqa: PLC0415

    if paths.STATE.resolve() != Path(os.environ["HB_STATE_DIR"]).resolve():
        raise SystemExit("the engine's paths were loaded before its private state folder was set")

    import ondemand as od  # noqa: PLC0415
    from hbweb import router  # noqa: PLC0415

    from upgrades import cache, engine, report  # noqa: PLC0415

    router._enable_kernels()
    team = getattr(a, "team", None)  # «My team», canonical (`main`)
    if od.song_domain.NOTE_WALK_KERNEL is None:
        emit({"type": "error", "message": "the compiled kernels are off"})
        return 1
    settings = engine.Settings(
        plan=not a.no_plan,
        **({"concurrency": a.concurrency} if a.concurrency else {}),
        **({"recycle_every": a.recycle_every} if a.recycle_every is not None else {}),
    )
    settings_doc = cache.request_settings(
        plan=not a.no_plan,
        cards=a.cards,
        blooms=a.blooms,
        limit=a.limit,
        base=a.base,
        rank=getattr(a, "rank", "mine"),
        focus=getattr(a, "focus", None),
        max_level=getattr(a, "max_level", None),
        team=team,
    )
    # the collection this run copied, with the checkout's other inputs and code as they are now:
    # one reading, every key of the run derived from it
    read_ = cache.reading(REPO, collection=copied)
    k = cache.key_of(read_, objectives, settings_doc)
    if a.key is not None and a.key != k:
        emit({"type": "error", "message": "the account changed as the run started: run it again"})
        return 1

    new = cache.new_cards(REPO)
    if a.cards:
        only = [c for c in a.cards.split(",") if c]
        new = [c for c in new if c in only]
    if a.limit:
        new = new[: a.limit]
    rating = None
    charts = objectives
    if "holomem" in objectives[0]:
        from upgrades.member_rating import Rating  # noqa: PLC0415

        try:
            rating = Rating(objectives[0], settings_doc, emit)
        except ValueError as exc:
            emit({"type": "error", "message": str(exc)})
            return 1
        charts = rating.charts
    job = engine.Job(
        objectives=charts,
        new=new,
        blooms=a.blooms != "no" and a.base == "account",
        only_blooms=None if a.blooms in (None, "no") else [c for c in a.blooms.split(",") if c],
        blooms_cap=a.limit,
        settings=settings,
        base=a.base,
        rank=settings_doc["rank"],
        focus=None if rating else settings_doc["focus"],
        rating_gains=rating.gains if rating else None,
        rating_combine=rating.combine if rating else None,
        max_level=settings_doc["max_level"],
        team=team,
    )
    # the last kept run of this base: its stage times give the time left before this run's own
    from upgrades import eta  # noqa: PLC0415

    # (a «My team» run: of that team, else of any team; the best team's has other stage times)
    last = cache.latest(REPO, base=a.base, team=team)
    if last is None and team is not None:
        last = cache.latest(REPO, base=a.base, team=cache.ANY)
    prior = eta.prior_of((last or {}).get("raw"))
    engine.prepare_process(settings)
    cancel = threading.Event()
    if a.stdin_cancel:
        stdin_cancel(cancel)
    emit(
        {
            "type": "plan",
            "key": k,
            "objectives": objectives,
            "new": len(new),
            "base": a.base,
            "native": True,
            **({"team": team} if team is not None else {}),
        }
    )
    # each objective's slice of an earlier run under the same inputs, code and settings
    slice_keys = {
        (o["difficulty"], o["key"]): cache.key_of(read_, [o], settings_doc) for o in charts if not rating
    }
    confirm = getattr(a, "confirm", None)
    shortlist = bool(
        settings.plan
        and job.base == "account"
        and not team
        and (rating or (len(charts) == 1 and charts[0]["song"]))
        and not a.limit
        and not a.cards
        and a.blooms is None
    )
    job.shortlist = shortlist
    saved = None
    if confirm:
        if shortlist and a.key == k:
            saved = cache.confirmable(k, objectives, settings_doc, confirm, REPO)
        if not saved:
            emit({"type": "error", "message": "The saved estimate is no longer available"})
            return 1
    if (
        (rating or shortlist)
        and not confirm
        and not a.fresh
        and not a.out
        and cache.read(k, REPO) is not None
    ):
        emit({"type": "done", "key": k, "path": str(cache.result_path(k, REPO))})
        return 0
    held = {}
    if not a.fresh and not shortlist:
        for at, sk in slice_keys.items():
            got = cache.read_slice(sk, REPO)
            if got is not None:
                held[at] = got
    run = engine.Run(
        job, work, emit=rating.progress if rating else emit, cancel=cancel, prior=prior, held=held
    )
    code = 0
    try:
        if saved is not None and confirm:
            from upgrades.shortlist import Shortlist  # noqa: PLC0415

            raw = Shortlist(run).confirm(saved, confirm)
        else:
            raw = run.run()
    except (engine.Cancelled, od.Cancelled):
        emit({"type": "cancelled"})
        return 2
    except Exception as exc:  # noqa: BLE001 -- every failure is an event
        traceback.print_exc()
        emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
        return 1
    finally:
        for shared in list(od._SHARED.values()):
            shared.close()
    if cancel.is_set():  # asked while the last step finished: no result
        emit({"type": "cancelled"})
        return 2
    evaluation = report.evaluate(raw, charts, settings.threshold, copied)
    if cancel.is_set():
        emit({"type": "cancelled"})
        return 2
    failures = cache.failures(raw, evaluation)
    if rating:
        evaluation = rating.combine(evaluation)
        raw["focus"] = settings_doc["focus"]
    errors = warnings_of(raw)
    doc = {
        "key": k,
        "inputs": read_[0],
        "created": time.time(),
        "minutes": (time.time() - t_start) / 60,
        "objectives": objectives,
        "settings": settings_doc,
        "new": new,
        "warnings": errors,
        "not_scored": not_scored(raw),
        "evaluation": evaluation,
        "raw": raw,
    }
    if "today_points" in raw:
        doc["base"] = {"today_points": raw.pop("today_points")}
    elif saved and "base" in saved:
        doc["base"] = saved["base"]
    if cache.reading(REPO) != read_:
        # the account (or catalogue, boards, banners, charts, code) is no longer what this run
        # copied and read: the result is of neither state, and nothing of it is kept, neither the
        # result (the cache's or `--out`) nor a slice
        emit({"type": "error", "message": "the account changed during the run"})
        return 1
    if failures:
        emit(incomplete_event(doc, failures))
        return 1
    parts = {}
    if raw.get("shortlist"):
        # A partial plan is not a slice for a later multi-objective run.
        slice_keys = {}
    for (d, okey), sk in slice_keys.items():
        part = engine.slice_of(raw, d, okey)
        if part is not None:
            parts[sk] = part
    target = cache.publish(k, doc, parts, REPO, cancel, a.out.resolve() if a.out else None)
    if target is None:
        emit({"type": "cancelled"})
        return 2
    emit({"type": "done", "key": k, "path": str(target), "minutes": doc["minutes"], "warnings": len(errors)})
    return code


def incomplete_event(doc: dict, failures: list[str]) -> dict:
    """Keep good quotes in the response only. Never substitute a screen score for a failed plan."""
    event: dict = {"type": "error", "incomplete": True, "message": failures[0], "errors": failures}
    evaluation = doc["evaluation"]
    confirmed = False
    for obj in evaluation["objectives"].values():
        for name, row in obj["actions"].items():
            if "error" in row:
                info = {"card": row["card"], "kind": row["kind"]}
                obj["actions"][name] = dict(info, status="unconfirmed", error=row["error"])
                evaluation["actions"].setdefault(name, info)
            elif row.get("status") == "confirmed":
                confirmed = True
    if confirmed:
        from hbweb.upgrades import summary  # noqa: PLC0415

        event["payload"] = dict(summary(doc), incomplete=True)
    return event


if __name__ == "__main__":
    raise SystemExit(main())
