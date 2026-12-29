"""The Upgrades page and its routes: the page is served and on the rail, a request names In general
and at most two songs, a kept result is answered without the engine's raw figures and with how to
obtain each card, and a run relays the engine's events and stops on cancel (a stand-in engine)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import textwrap
import threading
import urllib.request
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from hbweb import config, jobs
from hbweb import upgrades as route
from upgrades import cache

STATIC = Path(__file__).resolve().parent / "static"


@pytest.fixture(autouse=True)
def _data_on_this_pc(monkeypatch):
    """The game's data and the account count as read, on a clone that has neither too."""
    monkeypatch.setattr(config, "missing_search_inputs", lambda **_: [])


# ------------------------------------------------------------------ the page


def test_the_page_is_on_the_rail_after_the_optimizer():
    shell = (STATIC / "hb-shell.js").read_text("utf-8")
    assert shell.index('id: "optimizer"') < shell.index('id: "upgrades"') < shell.index('id: "event"')
    html = (STATIC / "upgrades.html").read_text("utf-8")
    assert 'data-page="upgrades"' in html
    for ref in ("/up-app.js", "/upgrades.css", "/hb-card.js", "/hb-shell.js"):
        assert ref in html


def test_the_page_and_its_script_are_served(web_base):
    with urllib.request.urlopen(web_base + "/upgrades") as r:
        assert r.status == 200
        assert b"up-app.js" in r.read()
    with urllib.request.urlopen(web_base + "/up-app.js") as r:
        assert r.status == 200


# ------------------------------------------------------------------ objectives and results


def test_at_most_two_songs():
    assert len(route.objectives_of("m0001,m0002,general")) == 3
    with pytest.raises(route.BadRequest):
        route.objectives_of("m0001,m0002,m0003")
    with pytest.raises(route.BadRequest):
        route.objectives_of("m0001:NORMAL")


def _doc(key: str) -> dict:
    act = {"kind": "new", "card": "card-x", "gain_pct": 1.5, "raw": {"u1_pct": 1.0}}
    team = ["card-l", ["card-a", "card-b", "card-c", "card-d", "card-x"]]
    return {
        "key": key,
        "created": 1.0,
        "minutes": 2.0,
        "objectives": [
            {"song": "", "difficulty": "EXPERT", "objective": "expected", "key": "general/EXPERT/expected"}
        ],
        "new": ["card-x"],
        "warnings": [],
        "evaluation": {
            "objectives": {
                "general/EXPERT/expected": {
                    "base_team": team,
                    "power_up_common_pct": 0.1,
                    "actions": {"new:card-x": dict(act, team=team)},
                }
            },
            "actions": {"new:card-x": {"card": "card-x", "kind": "new"}},
        },
        "raw": {"big": True},
    }


def test_summary_drops_the_raw_figures():
    s = route.summary(_doc("k"))
    assert "raw" not in s
    act = s["evaluation"]["objectives"]["general/EXPERT/expected"]["actions"]["new:card-x"]
    assert "raw" not in act
    assert act["gain_pct"] == 1.5
    assert s["evaluation"]["actions"]["new:card-x"]["kind"] == "new"


def test_summary_tells_the_page_which_actions_have_no_figure():
    assert route.summary(_doc("k"))["not_scored"] == {}
    left = {"new:card-y": "it has no row in the level curve"}
    assert route.summary(dict(_doc("k"), not_scored=left))["not_scored"] == left


class _Handler:
    def __init__(self, path: str, body: object = None) -> None:
        self.path = path
        self.body = body
        self.replies: list[tuple[int, dict]] = []

    def reply_json(self, code: int, obj: dict) -> None:
        self.replies.append((code, obj))

    def body_or_empty(self) -> object:
        return self.body if self.body is not None else {}


def test_serve_answers_the_current_result_else_the_newest_as_stale(monkeypatch, tmp_path):
    monkeypatch.setattr(cache, "key", lambda objectives, settings, repo: "now")
    monkeypatch.setattr(
        route, "obtaining", lambda ids, now: {"cards": {i: {"origin": "catalogue"} for i in ids}}
    )
    monkeypatch.setattr(route, "_card_rows", lambda ids, base="account": {i: {"id": i} for i in ids})
    monkeypatch.setattr(route.songs, "song_titles", lambda: {})
    kept: dict[str, dict] = {"old": _doc("old")}
    monkeypatch.setattr(cache, "read", lambda k, repo: kept.get(k))
    monkeypatch.setattr(cache, "latest", lambda repo, base=None: kept["old"])

    h = _Handler("/api/upgrades?objectives=general:EXPERT")
    route.serve(h)
    code, body = h.replies[0]
    assert code == 200
    assert body["result"] is None
    assert body["stale"]["key"] == "old"
    assert {"card-x", "card-l", "card-a"} <= set(body["cards"])

    kept["now"] = _doc("now")
    h = _Handler("/api/upgrades?objectives=general:EXPERT")
    route.serve(h)
    body = h.replies[0][1]
    assert body["result"]["key"] == "now"
    assert body["stale"] is None
    assert "raw" not in json.dumps(body)


def test_serve_refuses_a_bad_request():
    h = _Handler("/api/upgrades?objectives=m1,m2,m3")
    route.serve(h)
    assert h.replies[0][0] == 400


# ------------------------------------------------------------------ the run (a stand-in engine)

ENGINE = textwrap.dedent(
    """
    import json, sys
    def emit(e): print("@@ " + json.dumps(e), flush=True)
    emit({"type": "plan", "key": "k1"})
    print("a worker's line", flush=True)
    emit({"type": "progress", "stage": "screen", "done": 1, "total": 2})
    if sys.argv[1] == "wait":
        for line in sys.stdin:
            if line.strip() == "cancel":
                break
        emit({"type": "cancelled"})
        sys.exit(2)
    if sys.argv[1] == "crash":
        sys.exit(3)
    emit({"type": "done", "key": "k1"})
    """
)


def _events(job: jobs.Job) -> list[dict]:
    out = []
    while not job.events.empty():
        out.append(job.events.get())
    return out


@pytest.fixture
def engine(tmp_path):
    path = tmp_path / "engine.py"
    path.write_text(ENGINE)
    return lambda mode: [sys.executable, "-u", str(path), mode]


def test_a_run_relays_the_engines_events_and_its_result(engine, monkeypatch):
    monkeypatch.setattr(cache, "read", lambda k, repo: _doc(k))
    job = jobs.Job(job_id="t1")
    route.run_job(job, {"objectives": "general:EXPERT", "key": "k1"}, argv=engine("done"))
    kinds = [e["type"] for e in _events(job)]
    assert kinds == ["plan", "progress", "result", "end"]
    assert job.done


def test_cancel_reaches_the_engine(engine):
    job = jobs.Job(job_id="t2")
    stop = threading.Event()
    stop.set()
    route.run_job(job, {"objectives": "general:EXPERT", "key": "k1", "stop": stop}, argv=engine("wait"))
    kinds = [e["type"] for e in _events(job)]
    assert kinds[-2:] == ["cancelled", "end"]


def test_a_page_that_closes_leaves_the_run_going(engine, monkeypatch):
    """A closed event stream sets the job's own cancel flag; the run does not stop on it."""
    monkeypatch.setattr(cache, "read", lambda k, repo: _doc(k))
    job = jobs.Job(job_id="t5")
    job.cancel.set()
    route.run_job(
        job, {"objectives": "general:EXPERT", "key": "k1", "stop": threading.Event()}, argv=engine("done")
    )
    assert [e["type"] for e in _events(job)][-2:] == ["result", "end"]


def test_one_run_at_a_time_and_its_progress(monkeypatch):
    started: list = []

    def launch(runner, opts, name):
        job = jobs.Job(job_id=f"j{len(started)}")
        started.append(opts)
        return job

    monkeypatch.setattr(route.jobs, "launch", launch)
    monkeypatch.setattr(cache, "key", lambda objectives, settings, repo: "k")
    monkeypatch.setattr(route, "_RUNNING", {})
    first = _Handler("/api/upgrades/run", {"objectives": "general:EXPERT"})
    route.start(first)
    again = _Handler("/api/upgrades/run", {"objectives": "m0001,general"})
    route.start(again)
    assert len(started) == 1
    assert again.replies[0][1] == {"job_id": "j0", "key": "k", "already": True}
    job = route._RUNNING["job"]
    route._note(job, {"type": "progress", "stage": "screen", "done": 3, "total": 9, "eta_s": 50.0})
    route._RUNNING["last_at"] -= 12  # it arrived 12 s ago, on the server's own clock
    route._RUNNING["began"] -= 60
    state = route.running_state()
    assert state is not None
    assert state["progress"]["done"] == 3
    # the page counts the estimate down by this age, not by its own clock against the engine's
    assert 12 <= state["progress"]["age_s"] < 13 and state["progress"]["eta_s"] == 50.0
    assert 60 <= state["elapsed_s"] < 61  # a page that comes to the run shows its time from the start
    assert state["job"] is None  # not in the job registry: the page asks again for the progress
    stop = _Handler("/api/upgrades/cancel", {"job_id": "j0"})
    route.cancel(stop)
    assert stop.replies[0][1]["cancelling"] is True
    assert started[0]["stop"].is_set()
    job.done = True
    assert route.running_state() is None


def test_a_page_that_opens_mid_run_gets_its_rows_and_the_last_failure(monkeypatch):
    """The server gathers the rows of the run in progress as the page does (an estimate never
    replaces a confirmed row nor moves a confirmed base; an action confirmed out leaves) and
    answers them to the request the run is of; a failure is remembered per request key until its
    next run. All of it in memory."""
    monkeypatch.setattr(route, "_RUNNING", {})
    monkeypatch.setattr(route, "_FAILED", {})
    now = {"key": "k"}
    monkeypatch.setattr(cache, "key", lambda objectives, settings, repo: now["key"])
    monkeypatch.setattr(cache, "read", lambda k, repo: None)
    monkeypatch.setattr(cache, "focused", lambda objectives, settings, key, repo: None)
    monkeypatch.setattr(cache, "latest", lambda repo, base=None: None)
    monkeypatch.setattr(route, "obtaining", lambda ids, now: {"cards": {}})
    monkeypatch.setattr(route.songs, "song_titles", lambda: {})
    monkeypatch.setattr(route, "_card_rows", lambda ids, base="account": {i: {"id": i} for i in ids})
    monkeypatch.setattr(route.jobs, "launch", lambda runner, opts, name: jobs.Job(job_id="j0"))
    route.start(_Handler("/api/upgrades/run", {"objectives": "general:EXPERT"}))
    job = route._RUNNING["job"]
    okey = "every/EXPERT/expected"

    def part(base: int, rows: dict, named: list[str] | None = None) -> dict:
        head = {"key": okey, "base": base, "base_team": ["card-l", ["card-m"]], "actions": rows}
        acts = {n: {"card": f"card-{n[-1]}", "kind": "new"} for n in (named or rows)}
        return {"objectives": {okey: head}, "actions": acts}

    def row(pct: float) -> dict:
        return {"gain_pct": pct, "after": {"leader": "card-l", "members": ["card-n"]}}

    def get() -> dict:
        h = _Handler("/api/upgrades?objectives=general:EXPERT")
        route.serve(h)
        return h.replies[0][1]

    route._note(job, {"type": "progress", "provisional": part(3_300_000, {"new:a": row(2), "new:b": row(1)})})
    assert get()["running"]["partial"]["objectives"][okey]["base_est"] is True
    route._note(job, {"type": "progress", "confirmed": part(2_900_000, {"new:a": row(1.5)})})
    # an estimate that comes after: the confirmed row and the confirmed base stay
    route._note(
        job, {"type": "progress", "provisional": part(3_300_000, {"new:a": row(2), "new:c": row(0.5)})}
    )
    # confirmed out of the list: named without a row
    route._note(job, {"type": "progress", "confirmed": part(2_900_000, {}, ["new:b"])})
    body = get()
    got = body["running"]["partial"]
    rec = got["objectives"][okey]
    assert (rec["base"], rec["base_est"]) == (2_900_000, False)
    assert {n: (r["status"], r["gain_pct"]) for n, r in rec["actions"].items()} == {
        "new:a": ("confirmed", 1.5),
        "new:c": ("provisional", 0.5),
    }
    assert sorted(got["actions"]) == ["new:a", "new:c"]
    # the faces of those rows come with them
    assert {"card-a", "card-c", "card-l", "card-m", "card-n"} <= set(body["cards"])
    assert body["failed"] is None
    # what the page is given is a copy: the run goes on gathering
    got["objectives"][okey]["actions"].clear()
    assert len(route.running_state()["partial"]["objectives"][okey]["actions"]) == 2
    # another request is not answered with this run's rows
    now["key"] = "other"
    assert get()["running"]["partial"] is None

    # the run fails: its request is told until its next run, another request is not
    failure = {"type": "error", "incomplete": True, "message": "3 plans did not finish", "errors": ["x"]}
    route._note(job, failure, "k")
    job.done = True
    assert get()["failed"] is None
    now["key"] = "k"
    body = get()
    assert body["running"] is None
    assert body["failed"]["message"] == "3 plans did not finish" and body["failed"]["incomplete"] is True
    route.start(_Handler("/api/upgrades/run", {"objectives": "general:EXPERT"}))
    assert "k" not in route._FAILED and get()["failed"] is None
    # only the newest failures are remembered
    for i in range(route.FAILED_KEPT + 3):
        route._note(job, {"type": "error", "message": str(i)}, f"k{i}")
    assert len(route._FAILED) == route.FAILED_KEPT and "k0" not in route._FAILED


def test_a_failed_run_is_remembered_by_its_key(engine, monkeypatch):
    monkeypatch.setattr(route, "_FAILED", {})
    job = jobs.Job(job_id="t9")
    route.run_job(job, {"objectives": "general:EXPERT", "key": "kx"}, argv=engine("crash"))
    assert "exit 3" in route._FAILED["kx"]["message"]


def test_an_engine_that_dies_is_an_error(engine):
    job = jobs.Job(job_id="t3")
    route.run_job(job, {"objectives": "general:EXPERT", "key": "k1"}, argv=engine("crash"))
    events = _events(job)
    assert [e["type"] for e in events][-2:] == ["error", "end"]
    assert "exit 3" in events[-2]["message"]


def test_the_engine_runs_without_an_inherited_state_folder(monkeypatch, tmp_path):
    """The engine makes its own private state folder; a variable set in the server's
    environment is not passed on."""
    seen: dict = {}

    class _Popen:
        def __init__(self, argv, **kw):
            seen.update(kw)
            raise OSError("stop here")

    monkeypatch.setenv("HB_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(route.subprocess, "Popen", _Popen)
    job = jobs.Job(job_id="t4")
    route.run_job(job, {"objectives": "general:EXPERT", "key": "k1"})
    assert "HB_STATE_DIR" not in seen["env"]
    assert seen["cwd"] == str(config.REPO_ROOT)
    assert [e["type"] for e in _events(job)] == ["error", "end"]


# ------------------------------------------------------------------ what the page must not be told wrong


def _with_a_failed_card(key: str, *, named: bool) -> dict:
    doc = _doc(key)
    failed = {"error": "boom", "kind": "new", "card": "card-y"} if named else {"error": "boom"}
    doc["evaluation"]["objectives"]["general/EXPERT/expected"]["actions"]["new:card-y"] = failed
    return doc


@pytest.mark.parametrize("named", [True, False])
@pytest.mark.parametrize("as_current", [True, False])
def test_a_failed_card_does_not_lose_the_page(monkeypatch, named, as_current):
    """A result where one card failed is served, current or stale, whether its failed action
    names its card (now) or not (results kept before)."""
    doc = _with_a_failed_card("k", named=named)
    monkeypatch.setattr(cache, "key", lambda objectives, settings, repo: "k" if as_current else "other")
    monkeypatch.setattr(cache, "read", lambda k, repo: doc if k == "k" else None)
    monkeypatch.setattr(cache, "latest", lambda repo, base=None: doc)
    monkeypatch.setattr(route, "obtaining", lambda ids, now: {"cards": {}})
    monkeypatch.setattr(route.songs, "song_titles", lambda: {})
    monkeypatch.setattr(route, "_card_rows", lambda ids, base="account": {i: {"id": i} for i in ids})
    h = _Handler("/api/upgrades?objectives=general:EXPERT")
    route.serve(h)
    code, body = h.replies[0]
    assert code == 200
    assert "card-x" in body["cards"]
    shown = body["result"] if as_current else body["stale"]
    assert shown["key"] == "k"


def test_a_card_face_reads_any_collection_entry(monkeypatch):
    """A symbolic entry (`"max"`) or a missing one is no error when the faces are drawn."""
    catalogue = {
        "cards": [{"id": "a", "member": "A"}, {"id": "b", "member": "B"}, {"id": "c", "member": "C"}]
    }
    monkeypatch.setattr(
        config,
        "read_json",
        lambda path: (
            catalogue if path.name == "cards.json" else {"cards": {"a": "max", "b": None, "c": {"level": 7}}}
        ),
    )
    rows = route._card_rows({"a", "b", "c"})
    assert rows["c"]["level"] == 7
    assert rows["a"]["member"] == "A" and rows["b"]["member"] == "B"


def test_a_pc_without_an_account_gets_an_empty_page_and_a_run_says_what_is_missing(monkeypatch, tmp_path):
    (tmp_path / "data").mkdir()
    assert cache.owned_ids(tmp_path) == set()
    assert cache.checkout_collection(tmp_path) == {"trial": [], "cards": {}}
    cache.inputs_digest(tmp_path)  # the key of a request, without a file of the account

    asked: list = []
    missing = lambda **kw: asked.append(kw) or [tmp_path / "data" / "owned.json"]  # noqa: E731
    monkeypatch.setattr(config, "missing_search_inputs", missing)
    monkeypatch.setattr(route.subprocess, "Popen", lambda *_a, **_k: pytest.fail("the engine was started"))
    job = jobs.Job(job_id="t-missing")
    route.run_job(job, {"objectives": "general:EXPERT", "key": "k1"})
    events = [job.events.get_nowait() for _ in range(2)]
    assert [e["type"] for e in events] == ["error", "end"] and job.done
    assert "owned.json" in events[0]["message"] and "refresh" in events[0]["message"]
    assert asked == [{"account": True, "materials": True}]


def test_the_engine_is_told_the_key_it_must_answer(monkeypatch, tmp_path):
    seen: dict = {}

    class _Popen:
        def __init__(self, argv, **kw):
            seen["argv"] = argv
            raise OSError("stop here")

    monkeypatch.setattr(route.subprocess, "Popen", _Popen)
    route.run_job(jobs.Job(job_id="t6"), {"objectives": "general:EXPERT", "key": "abc"})
    argv = seen["argv"]
    assert argv[argv.index("--key") + 1] == "abc"


def test_a_result_under_another_key_is_an_error(engine, monkeypatch):
    """The stand-in answers `k1`; a run asked for another key reports it, not a result."""
    monkeypatch.setattr(cache, "read", lambda k, repo: _doc(k))
    job = jobs.Job(job_id="t7")
    route.run_job(job, {"objectives": "general:EXPERT", "key": "k2"}, argv=engine("done"))
    events = _events(job)
    assert [e["type"] for e in events][-2:] == ["error", "end"]


def test_cancel_names_the_run_it_stops(monkeypatch):
    monkeypatch.setattr(route.jobs, "launch", lambda runner, opts, name: jobs.Job(job_id="j-now"))
    monkeypatch.setattr(cache, "key", lambda objectives, settings, repo: "k")
    monkeypatch.setattr(route, "_RUNNING", {})
    route.start(_Handler("/api/upgrades/run", {"objectives": "general:EXPERT"}))
    stop = route._RUNNING["stop"]
    other = _Handler("/api/upgrades/cancel", {"job_id": "j-old"})
    route.cancel(other)
    assert other.replies[0][1]["cancelling"] is False
    assert not stop.is_set()
    mine = _Handler("/api/upgrades/cancel", {"job_id": "j-now"})
    route.cancel(mine)
    assert mine.replies[0][1]["cancelling"] is True
    assert stop.is_set()


class _Stream:
    """A handler for `GET /events/<id>`: what it replied, or the stream it wrote."""

    def __init__(self) -> None:
        import io  # noqa: PLC0415

        self.wfile = io.BytesIO()
        self.replied: list[int] = []
        self.status: int | None = None

    def reply(self, code: int, body: bytes, ctype: str) -> None:
        self.replied.append(code)

    def reply_json(self, code: int, obj: dict) -> None:
        self.replied.append(code)

    def send_response(self, code: int) -> None:
        self.status = code

    def send_header(self, *a) -> None:
        pass

    def end_headers(self) -> None:
        pass


def test_a_jobs_events_have_one_reader():
    """A second reader of a job's stream is refused and takes nothing from it: the one reading
    gets every event, its `end` included."""
    job = jobs.Job(job_id="one-reader", single_reader=True)
    with jobs.JOBS_LOCK:
        jobs.JOBS[job.job_id] = job
    job.streamed = True  # a page reads it already
    job.events.put({"type": "progress"})
    job.events.put({"type": "end"})
    second = _Stream()
    jobs.serve_events(second, job.job_id)
    assert second.replied == [409]
    assert second.status is None
    assert job.events.qsize() == 2
    with jobs.JOBS_LOCK:
        assert jobs.JOBS.pop(job.job_id) is job


def test_the_page_follows_a_run_it_did_not_start_by_its_progress():
    """`already`: the page reads the run's progress (GET) instead of opening its stream; Cancel
    names the run it shows."""
    js = (STATIC / "up-app.js").read_text("utf-8")
    assert "r.already" in js
    assert "job_id:" in js and "/api/upgrades/cancel" in js


def test_the_engine_gets_the_apps_process_settings(monkeypatch):
    """Quiet mode, low priority and the worker count reach the engine as they reach the
    Optimizer's searches (the environment), and nothing forces them on."""
    seen: dict = {}

    class _Popen:
        def __init__(self, argv, **kw):
            seen.update(kw)
            raise OSError("stop here")

    for name, value in (
        ("HBUILDER_LOW_PRIORITY", "1"),
        ("HBUILDER_QUIET", "0"),
        ("HBUILDER_WEB_WORKERS", "3"),
    ):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(route.subprocess, "Popen", _Popen)
    route.run_job(jobs.Job(job_id="t8"), {"objectives": "general:EXPERT", "key": "k1"})
    env = seen["env"]
    assert (env["HBUILDER_LOW_PRIORITY"], env["HBUILDER_QUIET"], env["HBUILDER_WEB_WORKERS"]) == (
        "1",
        "0",
        "3",
    )


def test_a_proposed_leader_teams_cards_have_faces():
    """A member only the unconfirmed leader team (`leader_team`) plays is among the cards the page
    gets faces for."""
    doc = _doc("k")
    act = doc["evaluation"]["objectives"]["general/EXPERT/expected"]["actions"]["new:card-x"]
    act["team"] = None
    act["leader_team"] = ["card-x", ["card-a", "card-b", "card-c", "card-d", "card-only-proposed"]]
    assert "card-only-proposed" in route._ids_of(route.summary(doc))


def test_each_base_is_asked_and_run_on_its_own(monkeypatch):
    """The page's base reaches the key, the kept result shown when none is current, and the
    engine's command line; a result of the other base is never served for this one."""
    asked: dict = {}

    def key(objectives, settings, repo):
        asked["settings"] = settings
        return "k-" + settings["base"]

    def latest(repo, base=None):
        asked["latest"] = base
        return None

    monkeypatch.setattr(cache, "key", key)
    monkeypatch.setattr(cache, "read", lambda k, repo: None)
    monkeypatch.setattr(cache, "latest", latest)
    monkeypatch.setattr(route.songs, "song_titles", lambda: {})
    h = _Handler("/api/upgrades?objectives=general:EXPERT&base=maxed")
    route.serve(h)
    code, body = h.replies[0]
    assert code == 200 and body["base"] == "maxed" and body["key"] == "k-maxed"
    assert asked["settings"]["base"] == "maxed" and asked["latest"] == "maxed"
    h = _Handler("/api/upgrades?objectives=general:EXPERT")
    route.serve(h)
    assert h.replies[0][1]["key"] == "k-account" and asked["latest"] == "account"
    h = _Handler("/api/upgrades?objectives=general:EXPERT&base=catalogue")
    route.serve(h)
    assert h.replies[0][0] == 400

    seen: dict = {}

    class _Popen:
        def __init__(self, argv, **kw):
            seen["argv"] = argv
            raise OSError("stop here")

    monkeypatch.setattr(route.subprocess, "Popen", _Popen)
    route.run_job(jobs.Job(job_id="t-base"), {"objectives": "general:EXPERT", "key": "k", "base": "maxed"})
    argv = seen["argv"]
    assert argv[argv.index("--base") + 1] == "maxed"
    with jobs.JOBS_LOCK:
        jobs.JOBS.pop("t-base", None)


def test_the_page_shows_the_runs_progress_with_the_optimizers_card():
    """The run's progress is the Optimizer's card (the running chibi, the stages, the time left
    the engine measures), and the page asks for its base."""
    js = (STATIC / "up-app.js").read_text("utf-8")
    assert 'from "/opt-progress.js"' in js and "measured: true" in js and "p.eta_s" in js and "p.age_s" in js
    # the GET and the POST are one selection, so the page finds the result its own Run kept
    assert (
        "M.query(M.selection(S))" in js
        and "const sel = M.selection(S);" in js
        and "body: JSON.stringify(sel)" in js
    )
    assert '["maxed", "Maxed"]' in js
    html = (STATIC / "upgrades.html").read_text("utf-8")
    assert '"three"' in html
    # `hidden` holds on the page's styled elements only with a rule of its own; on the maxed
    # base no bloom is an action
    css = (STATIC / "upgrades.css").read_text("utf-8")
    model = (STATIC / "up-model.js").read_text("utf-8")
    assert ".up [hidden]" in css and 'act.kind === "bloom" && ctx.base === "maxed"' in model
    # with no estimate (a first run) the bar still moves, by the stage's own count
    card = (STATIC / "opt-progress.js").read_text("utf-8")
    assert "(Math.max(0, active) + part) / steps.length" in card


def test_the_cards_time_is_rounded_before_its_minutes_are_taken():
    """119.6 s reads 2m 00s: rounding the seconds after taking the minutes gave 1m 60s."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    src = (STATIC / "opt-progress.js").read_text("utf-8")
    start = src.index("const secs = ")
    body = src[start : src.index("\n};", start) + 3]
    script = body + "\nconsole.log(JSON.stringify([null, 5, 59.6, 119.6, 223.2].map(secs)));"
    out = subprocess.run([node, "-e", script], capture_output=True, encoding="utf-8", check=True).stdout  # noqa: S603
    assert json.loads(out) == ["—", "5 s", "1m 00s", "2m 00s", "3m 43s"]


def test_the_steps_time_left_is_paced_from_the_first_count_seen():
    """The estimates start after a search no count shows: 21 s in it and one estimate a second
    after, 18 of 91 leave 73 s, not the 158 s of 39 s / 18. A page opened halfway reads the same
    pace. The searches that send no time of their own keep the rate since the step began."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    src = (STATIC / "opt-progress.js").read_text("utf-8")
    body = "\n".join(x for x in src.splitlines() if not x.startswith("import ")).replace("export ", "")
    script = (
        """
        let now = 0;
        const esc = x => x, fmt = esc, score = esc, noop = () => {};
        const runner = () => ({ el: {}, set: noop, follow: noop, stop: noop });
        const pace = () => ({ elapsed: () => now, step: noop, done: noop });
        const setInterval = () => 0, clearInterval = noop;
        const el = () => { const at = {}; return { setAttribute: noop, replaceWith: noop,
          querySelector: c => at[c] || (at[c] = el()), querySelectorAll: () => [] }; };
        const document = { createElement: el };
        """
        + body
        + """
        const said = (measured, counts) => {
          now = 0;
          const card = progressCard("x", ["a", "b"], { best: false, measured });
          for (const [t, done] of counts) { now = t; card.update({ active: 1, done, total: 91, eta: null }); }
          return card.el.querySelector(".pc-time").textContent;
        };
        console.log(JSON.stringify([
          said(true, [[0, 0], [21, 0], [22, 1], [39, 18]]),
          said(true, [[0, 0], [22, 1]]),
          said(true, [[5, 40], [15, 50]]),
          said(false, [[0, 0], [22, 1], [39, 18]]),
        ]));
        """
    )
    out = subprocess.run([node, "-e", script], capture_output=True, encoding="utf-8", check=True).stdout  # noqa: S603
    assert json.loads(out) == [
        "39 s · this step ~1m 13s left",
        "22 s",
        "15 s · this step ~41 s left",
        "39 s · this step ~2m 38s left",
    ]


def test_a_card_face_on_the_maxed_base_is_at_its_max(monkeypatch):
    """On the maxed base a face shows the state the base scored the card with: its rarity's level
    cap at the top limit break, bloom 5, whatever the account has."""
    catalogue = {
        "cards": [
            {"id": "card-00001-5-uniq-0001-00", "member": "A", "rarity": 5},
            {"id": "card-00002-5-uniq-0001-00", "member": "B", "rarity": "5★"},  # the catalogue's form
        ]
    }
    caps = {
        "level_cap_by_limit_break": {"rarity_5-attribute_1": [50, 60, 70, 75, 80]},
        "potential_by_rarity": {"5": {"max": 5, "mult_permil": [0, 1, 2, 3, 4, 5]}},
    }

    def read(path):
        if path.name == "cards.json":
            return catalogue
        if path.name == "card_caps.json":
            return caps
        return {"cards": {"card-00001-5-uniq-0001-00": {"level": 7, "bloom": 1}}}

    monkeypatch.setattr(config, "read_json", read)
    mine = route._card_rows({"card-00001-5-uniq-0001-00"})["card-00001-5-uniq-0001-00"]
    assert (mine["level"], mine["bloom"]) == (7, 1)
    maxed = route._card_rows({"card-00001-5-uniq-0001-00"}, "maxed")["card-00001-5-uniq-0001-00"]
    assert (maxed["level"], maxed["bloom"]) == (80, 5)
    starred = route._card_rows({"card-00002-5-uniq-0001-00"}, "maxed")["card-00002-5-uniq-0001-00"]
    assert (starred["level"], starred["bloom"]) == (80, 5)


# ------------------------------------------------------------------ revision: banners, event, link, states


def test_a_card_off_every_open_banner_names_its_last_one(tmp_path):
    """The last banner that featured a card and has closed, by its end; of a "Take your pick!"
    banner and its plain twin, the plain one; a banner still open is not a last one."""
    from upgrades import obtain

    rows = [
        {
            "gacha_id": "g1",
            "name": "Old",
            "start_time": 1_000_000,
            "end_time": 2_000_000,
            "pickup_card_ids": ["a"],
        },
        {
            "gacha_id": "g2p",
            "name": "Take your pick! New",
            "type": 2,
            "start_time": 3_000_000,
            "end_time": 4_000_000,
            "pickup_card_ids": ["a", "b"],
        },
        {
            "gacha_id": "g2",
            "name": "New",
            "start_time": 3_000_000,
            "end_time": 4_000_000,
            "pickup_card_ids": ["a"],
        },
        {
            "gacha_id": "g3",
            "name": "Open",
            "start_time": 3_000_000,
            "end_time": 9_000_000,
            "pickup_card_ids": ["c"],
        },
    ]
    (tmp_path / "banners.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    got = obtain.last_featured(tmp_path, 5_000)
    assert got["a"] == {"banner": "New", "start": 3_000.0, "end": 4_000.0}
    assert got["b"]["banner"] == "Take your pick! New"
    assert "c" not in got


def test_the_open_events_bonus_cards_are_marked_and_listed(monkeypatch):
    """The route names the open event's bonus per card of the result (its highest row, ‰) as
    `GET /api/event` reads it; the page marks those cards and lists them whatever they gain."""
    import event_mode

    from hbuilder.domain import marathon as mar

    rows = (
        mar.MarathonBonusRow(permil=300, character_id=None, card_id="card-x", rarity=None, bloom=None),
        mar.MarathonBonusRow(permil=300, character_id="chr-00015", card_id=None, rarity=None, bloom=None),
        mar.MarathonBonusRow(permil=300, character_id=None, card_id="card-other", rarity=None, bloom=None),
    )
    event = mar.MarathonEvent(name="Joyful Twinkle Night", rows_by_channel={"score": rows})
    monkeypatch.setattr(event_mode, "load_event_bundle", lambda path, key: ({}, event, ["k"]))
    assert route.event_bonus({"card-x", "card-l"}) == {
        "name": "Joyful Twinkle Night",
        "cards": {"card-x": 300},
    }

    def closed(path, key):
        raise mar.SchemaError("no event is open")

    monkeypatch.setattr(event_mode, "load_event_bundle", closed)
    assert route.event_bonus({"card-x"}) is None
    js = (STATIC / "up-app.js").read_text("utf-8")
    model = (STATIC / "up-model.js").read_text("utf-8")
    assert "nothing && !ctx.bonus(act.card)" in model and 'class="up-ev"' in js


def test_the_ranks_under_the_cards_are_the_achievements_ones(monkeypatch):
    """Each holomem's Holomem Rank from her EXP and her group's `CharacterLevel` (the board points
    are those of every rank up to hers), and the points of the top rank; None without the account."""
    from hbweb import achievements

    levels = [
        {"data": {"groupId": "g", "level": lv, "exp": exp, "skillTreePointQuantity": pts}}
        for lv, exp, pts in ((1, 0, 0), (2, 3, 7), (3, 7, 7), (4, 12, 8))
    ]
    tables = {
        "Character": [{"id": "chr-1", "data": {"characterLevelGroupId": "g"}}],
        "CharacterLevel": levels,
    }
    monkeypatch.setattr(achievements, "table", lambda name: tables.get(name))
    snapshot = {"characters": [{"character_id": "chr-1", "exp": 8}, {"character_id": "chr-x", "exp": 99}]}
    monkeypatch.setattr(config, "read_json", lambda path: snapshot if path == config.SNAPSHOT_PATH else None)
    assert route.holomem_ranks() == {"holomems": {"chr-1": {"rank": 3, "points": 14}}, "top_points": 22}
    monkeypatch.setattr(config, "read_json", lambda path: None)
    assert route.holomem_ranks() is None


def test_a_newer_results_teams_and_connect_cards_have_faces():
    doc = _doc("k")
    act = doc["evaluation"]["objectives"]["general/EXPERT/expected"]["actions"]["new:card-x"]
    act["before"] = {"leader": "card-b0", "members": ["card-b1", "card-b2", "card-b3", "card-b4", "card-b5"]}
    act["after"] = {
        "leader": "card-x",
        "members": ["card-b1", "card-b2", "card-b3", "card-b4", "card-a9"],
        "slot": "leader",
    }
    act["connect"] = {
        "holomem": "chr-00001",
        "board_card": "card-board",
        "node": "R-007",
        "socket": 2,
        "displaced": "card-gone",
    }
    ids = route._ids_of(route.summary(doc))
    assert {"card-b0", "card-b5", "card-a9", "card-board", "card-gone"} <= ids


# ------------------------------------------------------------------ «My team»

_L = "card-00006-4-cmmn-0000-00"
_M = [
    "card-00002-5-uniq-0104-00",
    "card-00019-5-uniq-0108-00",
    "card-00031-5-uniq-0105-00",
    "card-03005-5-uniq-0037-00",
    "card-03006-5-uniq-0038-00",
]


def test_a_team_reaches_the_key_the_stale_answer_and_the_command_line(monkeypatch):
    """The page's team, in its one form, is part of the settings every key comes from; the stale
    answer is of that team; the engine gets it; a card the account does not own is refused, and a
    team with no card is the best team."""
    from upgrades import team as myteam

    asked: dict = {}

    def key(objectives, settings, repo):
        asked["settings"] = settings
        return "k-team" if "team" in settings else "k-best"

    def latest(repo, base=None, **kw):
        asked["latest"] = kw
        return None

    monkeypatch.setattr(cache, "key", key)
    monkeypatch.setattr(cache, "read", lambda k, repo: None)
    monkeypatch.setattr(cache, "latest", latest)
    monkeypatch.setattr(cache, "owned_ids", lambda repo: {_L, *_M})
    monkeypatch.setattr(route.songs, "song_titles", lambda: {})
    monkeypatch.setattr(route, "_card_rows", lambda ids, base="account": {i: {"id": i} for i in ids})
    raw = {"leader": _L, "members": list(reversed(_M)), "locked": [0]}
    want = myteam.canonical(raw)
    h = _Handler("/api/upgrades?objectives=m0342:EXPERT&team=" + urllib.request.quote(json.dumps(raw)))
    route.serve(h)
    code, body = h.replies[0]
    assert code == 200 and body["key"] == "k-team" and body["team"] == want
    assert asked["settings"]["team"] == want and asked["latest"] == {"team": want}
    # the team's own faces, before any result of it is kept
    assert set(body["cards"]) == {_L, *_M}
    # and those a run has confirmed so far, asked for by id (an ill-formed one is left out)
    h = _Handler("/api/upgrades?objectives=m0342:EXPERT&faces=card-00014-5-uniq-0075-00,../x")
    route.serve(h)
    assert set(h.replies[0][1]["cards"]) == {"card-00014-5-uniq-0075-00"}
    empty = {"leader": None, "members": [None] * 5, "locked": []}
    h = _Handler("/api/upgrades?objectives=m0342:EXPERT&team=" + urllib.request.quote(json.dumps(empty)))
    route.serve(h)
    assert h.replies[0][1]["key"] == "k-best" and "team" not in asked["settings"] and asked["latest"] == {}
    stranger = dict(raw, members=[*_M[:4], "card-03006-5-uniq-0999-00"])
    h = _Handler("/api/upgrades?team=" + urllib.request.quote(json.dumps(stranger)))
    route.serve(h)
    assert h.replies[0][0] == 400 and "not on the account" in h.replies[0][1]["error"]
    h = _Handler("/api/upgrades?team=%7B")
    route.serve(h)
    assert h.replies[0][0] == 400

    assert route.command("m0342:EXPERT:expected", "k") == route.command(
        "m0342:EXPERT:expected", "k", "account", None
    )
    argv = route.command("m0342:EXPERT:expected", "k", "account", want)
    assert json.loads(argv[argv.index("--team") + 1]) == want

    launched: dict = {}
    monkeypatch.setattr(
        route.jobs, "launch", lambda fn, opts, kind: launched.update(opts) or NS(job_id="j", done=False)
    )
    route._RUNNING.clear()
    h = _Handler("/api/upgrades/run", {"objectives": "m0342:EXPERT", "team": raw})
    route.start(h)
    assert h.replies[0] == (200, {"job_id": "j", "key": "k-team"})
    assert launched["team"] == want
    route._RUNNING.clear()
    h = _Handler("/api/upgrades/run", {"objectives": "m0342:EXPERT", "team": stranger})
    route.start(h)
    assert h.replies[0][0] == 400


def test_a_confirmation_and_a_rating_runs_songs_as_a_page_that_opens_is_told(monkeypatch):
    """A page that opens mid-run is told the songs a Holomem Rating run has scored its base team on
    (each chart once, the newest figure), and whether the run is the confirmation of one row of a
    kept result: that one gathers no rows of its own, the kept result stays the list."""
    monkeypatch.setattr(route, "_RUNNING", {})
    monkeypatch.setattr(route, "_FAILED", {})
    now = {"key": "k"}
    monkeypatch.setattr(cache, "key", lambda objectives, settings, repo: now["key"])
    monkeypatch.setattr(cache, "read", lambda k, repo: None)
    monkeypatch.setattr(cache, "focused", lambda objectives, settings, key, repo: None)
    monkeypatch.setattr(cache, "latest", lambda repo, base=None: None)
    monkeypatch.setattr(route, "obtaining", lambda ids, now: {"cards": {}})
    monkeypatch.setattr(route.songs, "song_titles", lambda: {})
    monkeypatch.setattr(route, "_card_rows", lambda ids, base="account": {i: {"id": i} for i in ids})
    monkeypatch.setattr(route.jobs, "launch", lambda runner, opts, name: jobs.Job(job_id="j0"))
    route.start(_Handler("/api/upgrades/run", {"objectives": "general:EXPERT"}))
    job = route._RUNNING["job"]

    def get() -> dict:
        h = _Handler("/api/upgrades?objectives=general:EXPERT")
        route.serve(h)
        return h.replies[0][1]

    def chart(song: str, difficulty: str, points: int) -> dict:
        return {
            "type": "progress",
            "stage": "base",
            "chart": {"song": song, "difficulty": difficulty, "points": points},
        }

    assert (get()["running"]["charts"], get()["running"]["confirm"]) == ([], None)
    for event in (chart("m1", "EXPERT", 5), chart("m2", "HARD", 7), chart("m1", "EXPERT", 9)):
        route._note(job, event)
    route._note(job, {"type": "progress", "stage": "base", "chart": None})
    assert [(c["song"], c["points"]) for c in get()["running"]["charts"]] == [("m2", 7), ("m1", 9)]
    # another request is not told this run's songs
    now["key"] = "other"
    assert get()["running"]["charts"] == []
    now["key"] = "k"

    # the confirmation of one row: named, and its row is not gathered as a run's rows
    route._RUNNING["confirm"] = "new:card-a"
    okey = "every/EXPERT/expected"
    part = {
        "objectives": {okey: {"key": okey, "base": 1, "actions": {"new:card-a": {"gain_pct": 1.0}}}},
        "actions": {"new:card-a": {"card": "card-a", "kind": "new"}},
    }
    route._note(job, {"type": "progress", "stage": "plan", "confirmed": part})
    running = get()["running"]
    assert running["confirm"] == "new:card-a" and running["partial"] is None
    assert running["progress"]["stage"] == "plan"
