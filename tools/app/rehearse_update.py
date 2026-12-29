"""Rehearse an update and a first install of a built package, on this PC and without the network.

    python tools/app/rehearse_update.py --from holobuilder-0.3.0.zip --to build/holobuilder-0.3.1.zip
        --data FOLDER [--work DIR] [--song m0342] [--no-search] [--keep]

Everything happens in folders of its own (`--work`, emptied first; a temporary one by default): the
real install, its shortcuts and its entry in Windows' Apps are never read or written. Two
installers' own code runs, the one inside --from (as the exe of that release) and this checkout's
(installer.Api, the one the setup exe is frozen from), against a server on 127.0.0.1 that answers
version.json, signed with a key made for the run, and the packages. `--data` is laid
over an install as its user's: `state/`, `data/owned.json`, `data/gacha/` and the dumps (the `inputs` of a
frozen test set, `tests/golden/freeze.py`, never someone's account); made-up settings and browser
storage are added to it.

  1. --from is installed by its own installer, given the user's data and started: its pages answer.
  2. Its own installer begins the update to --to and stops with a file in use. One that keeps the
     data whatever stops it (release_channel.SAFE_SETUP and later) leaves everything as it was. An
     earlier one, with --to published as releases were before the barrier, leaves the data out of the
     app. Then --to is published with the barrier, and that installer, run again as an update, as its
     "Try again" and as a reinstall, changes nothing. This checkout's puts everything back, and keeps
     what it found.
  3. It is updated to --to three times that do not get there: with a file of the app in use, and cut
     as by a power failure at two different steps. Each time the old app and every user file are back
     as they were. Then it is updated. Every user file is there with the path, kind, length and bytes it
     had; nothing of the old version's code is left.
  4. The updated app starts as its shortcut starts it (launcher.main, with a stand-in window): it
     opens on the Optimizer, every page answers, and a search finds teams, with no compiler on the
     PATH.
  5. --to is installed in a new folder and started: its pages answer, and with the same data the
     same search gives the same teams as the updated one.

Exit 1 with what failed. The result is also written to DIR/rehearsal.json.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from collections.abc import Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))  # this checkout's hbuilder first
from hbuilder import paths  # noqa: E402

if str(paths.APP_DIR) not in sys.path:
    sys.path.insert(0, str(paths.APP_DIR))
import installer  # noqa: E402
import release_channel  # noqa: E402
import signing  # noqa: E402

TOKEN = "rehearsal-" + "0" * 32
SETUP = b"MZ this release's installer"
PAGES = (
    "/optimizer",
    "/upgrades",
    "/event",
    "/cards",
    "/holoboard",
    "/pulls",
    "/parkview",
    "/holowork",
    "/inventory",
    "/achievements",
)
"""The pages the updated app and a new install must answer. The previous release is asked only
for those its own package ships (`shipped_pages`): a page this release adds is not there yet."""
APIS = ("/api/meta", "/api/songs?difficulty=EXPERT", "/api/board", "/api/collection", "/api/resources")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Failed(Exception):
    pass


# ---------------------------------------------------------------- the server an install asks
class ReleaseServer:
    """version.json, signed with a key of this run, and the package it names, on 127.0.0.1."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.asked: list[str] = []  # every route, in order
        files, asked = self.files, self.asked

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802
                asked.append(self.path.lstrip("/"))
                if self.path == "/auth/me":
                    body = b'{"status": "approved", "username": "rehearsal"}'
                else:
                    body = files.get(self.path.lstrip("/"), b"")
                self.send_response(200 if body else 404)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def release_before_the_barrier(self, package: Path, version: str, oldest: str) -> None:
        """`package` published as releases were up to 0.2.23: an old installer goes on with it."""
        data = package.read_bytes()
        meta = {
            "latest": version,
            "min_version": oldest,
            "notes": "rehearsal",
            "setup_min": "1.0.0",
            "url": f"app/{package.name}",
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }
        meta["sig"] = signing.sign(signing.canonical(meta))
        self.files.clear()
        self.asked.clear()
        self.files[meta["url"]] = data
        self.files["app/version.json"] = json.dumps(meta).encode()

    def release(self, package: Path, version: str, oldest: str, setup: bytes = SETUP) -> None:
        """`package` published as `release_channel` publishes it, with `setup` as its installer."""
        data = package.read_bytes()
        about = {"url": f"app/{package.name}", "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        exe = {
            "setup_url": f"app/{installer.SETUP_NAME}",
            "setup_sha256": hashlib.sha256(setup).hexdigest(),
            "setup_size": len(setup),
        }
        self.files.clear()
        self.asked.clear()
        self.files[about["url"]] = data
        self.files[exe["setup_url"]] = setup
        self.files["app/version.json"] = release_channel.version_file(
            latest=version, min_version=oldest, notes="rehearsal", package=about, setup=exe
        )


@contextlib.contextmanager
def rehearsal_server(work: Path) -> Iterator[ReleaseServer]:
    """A ReleaseServer, this process's installer pointed at it, and a release key of the run."""
    from Crypto.PublicKey import ECC  # noqa: PLC0415

    key = ECC.generate(curve="ed25519")
    pem = work / "rehearsal_key.pem"
    pem.write_text(key.export_key(format="PEM"), "utf8")
    server = ReleaseServer()
    kept = signing.PRIVATE, signing.RELEASE_PUBKEY, installer.SERVER_URL, installer.LOCK, dict(os.environ)
    installer.LOCK = f"holobuilder-rehearsal-{os.getpid()}"  # not the one a real installer takes
    signing.PRIVATE = pem
    signing.RELEASE_PUBKEY = key.public_key().export_key(format="raw").hex()
    installer.SERVER_URL = server.url
    os.environ["HB_SETUP_SHORTCUTS"] = str(work / "shortcuts")
    os.environ["HB_SETUP_NO_REGISTRY"] = "1"
    os.environ["HB_SETUP_TOKEN"] = TOKEN
    try:
        yield server
    finally:
        signing.PRIVATE, signing.RELEASE_PUBKEY, installer.SERVER_URL, installer.LOCK, env = kept
        os.environ.clear()
        os.environ.update(env)
        server.http.shutdown()
        server.http.server_close()
        pem.unlink()


def run_installer(mode: str, folder: Path, *, put_back: bool = False, mine: bool | None = True) -> list[dict]:
    """installer.Api's own run (or only its "put my data back") -> its events; Failed with its message
    when it stopped. `mine`: what the person answers if asked whose the data beside the install is."""
    api = installer.Api(mode, None, str(folder))
    events: list[dict] = []
    api._emit = lambda **ev: events.append(ev)  # type: ignore[method-assign]
    run = api._put_back if put_back else api._run
    run()
    if events[-1]["step"] == "whose" and mine is not None:
        api._mine = mine
        run()
    if events[-1]["step"] != ("back" if put_back else "done"):
        raise Failed(f"{mode} of {folder.name}: {events[-1].get('message')}")
    return events


# An earlier installer's own modules, in a process of their own: they are not this checkout's.
OLD_RUN = """
import json, sys
job = json.loads(sys.argv[1])
sys.path.insert(0, job["modules"])
try:
    import signing
    signing.RELEASE_PUBKEY = job["key"]
except ImportError:
    pass  # older than the signature
import installer
installer.SERVER_URL = job["server"]
installer.make_shortcut = lambda *a: None
api = installer.Api(job["mode"], None, job["folder"])
shown = api.info()
held = open(job["hold"], "rb") if job["hold"] else None
for _run in range(job["runs"]):
    events = []
    api._emit = lambda **ev: events.append(ev)
    api._run()
    print("RAN " + json.dumps(events[-1]), flush=True)
"""
OLD_MODULES = ("installer.py", "setup_exe.py", "signing.py", "system_trust.py")


def run_old_installer(
    modules: Path, server: ReleaseServer, mode: str, folder: Path, *, hold: Path | None = None, runs: int = 1
) -> list[dict]:
    """The installer whose source is in `modules`, as its window runs it: what it shows first, then the
    run, again in the same window each time after the first. `hold`: a file something is using.
    -> the last thing each run said."""
    job = {
        "modules": str(modules),
        "server": server.url,
        "key": signing.RELEASE_PUBKEY,
        "mode": mode,
        "folder": str(folder),
        "hold": str(hold) if hold else None,
        "runs": runs,
    }
    ran = subprocess.run(
        [sys.executable, "-c", OLD_RUN, json.dumps(job)],
        env={**os.environ, "HB_SETUP_URL": server.url},  # the first ones read it from there
        capture_output=True,
        text=True,
        encoding="utf8",
        check=False,
    )
    said = [json.loads(line[4:]) for line in ran.stdout.splitlines() if line.startswith("RAN ")]
    if len(said) != runs:
        raise Failed(f"the old installer did not run: {ran.stderr[-600:]}")
    return said


def old_modules(package: Path, into: Path) -> Path:
    """The installer's source a built package carries."""
    with zipfile.ZipFile(package) as zf:
        into.mkdir()
        for name in OLD_MODULES:
            (into / name).write_bytes(zf.read(f"app/tools/app/{name}"))
    return into


def is_safe(modules: Path) -> bool:
    """Whether the installer in `modules` keeps the data whatever stops it, and so reads a release
    published with the barrier; the ones before it read only those published without."""
    found = re.search(r'^SETUP_VERSION = "([\d.]+)"', (modules / "installer.py").read_text("utf8"), re.M)
    return found is not None and installer._vkey(found[1]) >= installer._vkey(release_channel.SAFE_SETUP)


# ---------------------------------------------------------------- the user's data
def put_user_data(app: Path, data: Path | None) -> None:
    """`data`'s preserved folders, and what a person's use leaves: settings, the window's storage
    (the Optimizer's options, the saved Compare teams), an exported team."""
    if data is not None:
        for rel in (r.removeprefix("app/") for r in installer.PRESERVE):
            if (data / rel).is_dir():
                shutil.copytree(data / rel, app / rel, dirs_exist_ok=True)
            elif (data / rel).is_file():
                (app / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(data / rel, app / rel)
    made_up = {
        "state/app_settings.json": json.dumps({"region": "jp", "workers": 3, "holomem": "chr-00005"}),
        "state/webview/app_version.txt": "0.0.1",
        "state/webview/EBWebView/Default/Local Storage/leveldb/000003.log": "hb.versus, hb.optimizer",
        "state/client_profile.json": "{}",
        "data/gacha/pulls.jsonl": "",
    }
    for rel, text in made_up.items():
        if not (app / rel).exists():
            (app / rel).parent.mkdir(parents=True, exist_ok=True)
            (app / rel).write_text(text, "utf8")


# what the app itself rewrites at a start: its log and its record of the version
OWN_RECORDS = re.compile(r"^app/state/(server\.log|webview/app_version\.txt|app_icon_.*)")


def user_files(folder: Path) -> dict[str, tuple[str, int, str]]:
    """{path: (what it is, its length, its SHA-256)} of everything an update must keep, read whole."""
    found = {}
    for rel in installer.user_data(folder):
        for inside, about in installer.index(folder / rel).items():
            name = f"{rel}/{inside}" if inside else rel
            if not OWN_RECORDS.match(name):
                found[name] = about
    return found


def code_files(folder: Path) -> set[str]:
    """The install's files that are not the user's, as an update leaves them."""
    kept = tuple(installer.PRESERVE)
    return {
        rel
        for part in ("app", "runtime")
        for p in (folder / part).rglob("*")
        if p.is_file()
        and "__pycache__" not in p.parts
        and not (rel := p.relative_to(folder).as_posix()).startswith(kept)
    }


# ---------------------------------------------------------------- the app, started
# Run by the package's own interpreter: launcher.main() as the shortcut runs it, with a window that
# only notes where it is sent. It starts the engine, opens the app and waits for a line on stdin.
DRIVER = """
import json, sys, types
class Window:
    def __init__(self):
        self.events = types.SimpleNamespace(shown=Hook(), closed=Hook(), loaded=Hook())
        self.urls = []
    def load_url(self, url): self.urls.append(url)
    def get_current_url(self): return "start"
class Hook:
    def __iadd__(self, f): return self
webview = types.ModuleType("webview")
webview.settings = {}
made = []
def create_window(title, **kw):
    made.append((Window(), kw["js_api"]))
    return made[-1][0]
def start(**kw):
    import app_settings
    window, api = made[-1]
    api.url = api._start_server(app_settings.load())
    api.open_app()
    print("OPENED " + json.dumps({"url": window.urls[-1], "version": launcher.app_version()}), flush=True)
    sys.stdin.readline()
webview.create_window, webview.start = create_window, start
sys.modules["webview"] = webview
import launcher
launcher.APP_PORT = int(sys.argv[1])
sys.exit(launcher.main())
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def bare_env(work: Path, server: str) -> dict[str, str]:
    """A PC of its own: no compiler, no Python, no game (nor its SQLCipher, so the game's tables are
    read from the synced exports, as on a user's PC), its own user folders, no real server."""
    windows = os.environ.get("SystemRoot", r"C:\Windows")
    home = work / "user"
    for name in ("Local", "Roaming", "Temp"):
        (home / name).mkdir(parents=True, exist_ok=True)
    return {
        "SystemRoot": windows,
        "SystemDrive": os.environ.get("SystemDrive", "C:"),
        "PATH": rf"{windows}\System32;{windows}",
        "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        "USERPROFILE": str(home),
        "LOCALAPPDATA": str(home / "Local"),
        "APPDATA": str(home / "Roaming"),
        "TEMP": str(home / "Temp"),
        "TMP": str(home / "Temp"),
        "NUMBER_OF_PROCESSORS": os.environ.get("NUMBER_OF_PROCESSORS", "4"),
        "HB_NO_GAME": "1",
        "HB_SERVER_URL": server,
        "HBUILDER_CUTOFFS_POLL_MIN": "0",
        "HB_MASTER_NO_FETCH": "1",
        "HB_MASTER_REPO": str(work / "absent" / "master"),
        "HOLODREAMS_DIR": str(work / "absent" / "game"),
        "HOLODREAMS_SQLCIPHER": str(work / "absent" / "sqlcipher.dll"),
    }


@contextlib.contextmanager
def running(folder: Path, work: Path, server: str) -> Iterator[tuple[str, str]]:
    """The installed app, started -> (its engine's address, the page it opened on)."""
    log = work / f"{folder.name}.log"
    with open(log, "ab") as err:
        proc = subprocess.Popen(
            [str(folder / "runtime" / "python.exe"), "-u", "-c", DRIVER, str(free_port())],
            cwd=str(folder),
            env=bare_env(work, server),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=err,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            opened = None
            for line in proc.stdout or ():
                if line.startswith("OPENED "):
                    opened = json.loads(line[7:])
                    break
            if opened is None:
                raise Failed(f"{folder.name} did not start (see {log})")
            base, _, page = opened["url"].rpartition("/")
            yield base, "/" + page
        finally:
            try:
                proc.communicate("\n", timeout=30)  # launcher.main stops its engine and ends
            except subprocess.TimeoutExpired:
                proc.kill()
                raise Failed(f"{folder.name} did not close") from None


def get(url: str) -> bytes:
    with OPENER.open(url, timeout=120) as r:
        return r.read()


def post(base: str, route: str, body: dict) -> dict:
    key = re.search(r'<meta name="hb-session" content="([^"]+)">', get(base + "/optimizer").decode())
    headers = {"Content-Type": "application/json", **({"X-HB-Session": key[1]} if key else {})}
    req = urllib.request.Request(base + route, data=json.dumps(body).encode(), headers=headers)
    with OPENER.open(req, timeout=120) as r:
        return json.loads(r.read())


def shipped_pages(package: Path) -> tuple[str, ...]:
    """The pages of `PAGES` whose `static/<name>.html` is in the package."""
    with zipfile.ZipFile(package) as zf:
        names = set(zf.namelist())
    return tuple(p for p in PAGES if f"app/tools/web/static{p}.html" in names)


def pages_answer(base: str, pages: tuple[str, ...]) -> None:
    for page in pages:
        if not get(base + page):
            raise Failed(f"{page} is empty")


def apis_answer(base: str) -> None:
    for route in APIS:
        doc = json.loads(get(base + route))
        if isinstance(doc, dict) and ("error" in doc or doc.get("available") is False):
            raise Failed(f"{route}: {str(doc)[:200]}")


def search(base: str, song: str) -> list:
    """The teams of one song search with the account: [leader, members, expected]."""
    job = post(base, "/api/search", {"song": song, "difficulty": "EXPERT", "basis": "account"})["job_id"]
    rows = None
    with OPENER.open(f"{base}/events/{job}", timeout=900) as stream:
        for raw in stream:
            line = raw.decode().strip()
            if not line.startswith("data:"):
                continue
            event = json.loads(line[5:])
            if event.get("type") == "error":
                raise Failed(f"the search stopped: {event.get('message')}")
            if event.get("type") == "result":
                rows = [[r["leader"], sorted(r["members"]), r["best"]] for r in event["payload"]["rows"]]
            if event.get("type") == "end":
                break
    if not rows:
        raise Failed("the search found no team")
    return rows


# ---------------------------------------------------------------- an update that does not get there
class Cut(BaseException):
    """The PC goes off: nothing after it runs."""


@contextlib.contextmanager
def cut_after(steps: int) -> Iterator[None]:
    """The installer's renames stop for good after `steps` of them."""
    real, left = installer.rename, [steps]

    def rename(src: Path, dst: Path) -> None:
        if not left[0]:
            raise Cut
        left[0] -= 1
        real(src, dst)

    installer.rename = rename
    try:
        yield
    finally:
        installer.rename = real


def interrupted(folder: Path) -> None:
    """Update `folder` with a file in use, then cut with its data half moved and with everything but
    the app in place: it is as it was every time."""
    before, code = user_files(folder), code_files(folder)
    steps_in_all = 2 * len(installer.PARTS) + len(installer.user_data(folder))

    def same(what: str) -> None:
        if user_files(folder) != before or code_files(folder) != code:
            raise Failed(f"an update stopped by {what} did not leave the install as it was")

    with open(folder / "app" / "tools" / "app" / "launcher.py", "rb"):
        try:
            run_installer("update", folder)
        except Failed as exc:
            if "Close holobuilder" not in str(exc):
                raise
        else:
            raise Failed("an update with a file in use went through")
    same("a file in use")
    for steps in (len(installer.PARTS) + 1, steps_in_all - 2):
        with cut_after(steps):
            try:
                run_installer("update", folder)
            except Cut:
                pass
            else:
                raise Failed(f"the update took fewer than {steps + 1} steps")
        if (folder / "runtime").exists():
            raise Failed(f"cut after {steps} steps, there is an app that would open without its data")
        run_installer("update", folder, put_back=True)
        same(f"a cut after {steps} steps")


def tree(folder: Path) -> dict[str, tuple[str, int, str]]:
    """Everything in `folder`, read whole."""
    return installer.index(folder)


def stopped_by_its_own_installer(folder: Path, modules: Path, server: ReleaseServer) -> None:
    """The release `server` offers, begun by the safe installer in `modules` with a file in use."""
    before, code = user_files(folder), code_files(folder)
    in_use = folder / "app" / "tools" / "app" / "launcher.py"
    (said,) = run_old_installer(modules, server, "update", folder, hold=in_use)
    if said["step"] != "error" or "Close holobuilder" not in str(said.get("message")):
        raise Failed(f"its own installer did not stop at a file in use: {said}")
    if user_files(folder) != before or code_files(folder) != code:
        raise Failed("its own installer, stopped by a file in use, did not leave the install as it was")


def stopped_by_the_old_installer(
    folder: Path, modules: Path, server: ReleaseServer, new: Path, version: str, oldest: str
) -> None:
    """What happens today to someone whose update stops, with the barrier up, and how it ends."""
    before, code = user_files(folder), code_files(folder)
    in_use = folder / "app" / "tools" / "app" / "launcher.py"
    server.release_before_the_barrier(new, version, oldest)
    run_old_installer(modules, server, "update", folder, hold=in_use)
    work = folder.parent / installer.LEGACY
    if not installer.legacy(folder) or len(user_files(folder)) >= len(before):
        raise Failed("the old installer did not stop half-way: there is nothing to rehearse")

    server.release(new, version, oldest)
    was = tree(folder), tree(work)
    said = run_old_installer(modules, server, "update", folder, runs=2)
    said += run_old_installer(modules, server, "install", folder)
    if any(s["step"] != "error" for s in said) or f"app/{new.name}" in server.asked:
        raise Failed(f"an old installer went on past the barrier: {said}")
    if (tree(folder), tree(work)) != was:
        raise Failed("an old installer stopped at the barrier and had changed something")

    run_installer("update", folder, put_back=True)
    if user_files(folder) != before or code_files(folder) != code:
        raise Failed("the data an old installer left out of the app was not all put back")
    kept = {sha for _what, _length, sha in tree(folder).values()}
    lost = {sha for _what, _length, sha in before.values()} - kept
    if lost:
        raise Failed(f"{len(lost)} of the user's files are gone")


# ---------------------------------------------------------------- the rehearsal
def version_of(package: Path) -> str:
    with zipfile.ZipFile(package) as zf:
        return zf.read("app/tools/app/VERSION").decode().strip()


def rehearse(old: Path, new: Path, data: Path | None, work: Path, song: str | None) -> dict:
    result: dict = {"from": version_of(old), "to": version_of(new), "checks": []}
    old_pages = shipped_pages(old)
    unshipped = sorted(set(PAGES) - set(shipped_pages(new)))
    if unshipped:
        raise Failed(f"{result['to']} does not ship {unshipped}")

    def passed(what: str) -> None:
        result["checks"].append(what)
        print("  ok   ", what, flush=True)

    with rehearsal_server(work) as server:
        updated, fresh = work / "updated", work / "fresh"
        modules = old_modules(old, work / "old-installer")
        safe = is_safe(modules)
        publish = server.release if safe else server.release_before_the_barrier
        publish(old, result["from"], result["from"])
        (said,) = run_old_installer(modules, server, "install", updated)
        if said["step"] != "done":
            raise Failed(f"{result['from']}'s installer did not install it: {said.get('message')}")
        put_user_data(updated / "app", data)
        before_code = code_files(updated)
        with running(updated, work, server.url) as (base, _page):
            pages_answer(base, old_pages)
            if data is not None:
                apis_answer(base)
        passed(f"{result['from']} installed by its own installer, given the user's data and started")

        before = user_files(updated)
        if not safe:
            stopped_by_the_old_installer(updated, modules, server, new, result["to"], result["from"])
            passed(
                "its update stopped by a file in use: the barrier stops it, and the new installer ends it whole"
            )
        server.release(new, result["to"], result["from"])
        if safe:
            stopped_by_its_own_installer(updated, modules, server)
            passed("its own installer, stopped by a file in use, left everything as it was")
        interrupted(updated)
        passed("an update stopped by a file in use, and two cut half-way, left everything as it was")
        run_installer("update", updated)
        after = user_files(updated)
        changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        if changed:
            raise Failed(f"the update did not keep {len(changed)} user file(s): {changed[:10]}")
        passed(f"updated to {result['to']}: {len(before)} user files kept, byte for byte")
        with zipfile.ZipFile(new) as zf:
            kept = tuple(installer.PRESERVE)
            packed = {n for n in zf.namelist() if not n.endswith("/") and not n.startswith(kept)}
        now = code_files(updated)
        if now != packed:
            raise Failed(f"the update left {sorted(now - packed)[:5]} and lacks {sorted(packed - now)[:5]}")
        passed(f"the code is the package's and nothing else ({len(before_code - packed)} old files gone)")

        with running(updated, work, server.url) as (base, page):
            app = json.loads(get(base + "/api/app"))
            if (page, app["version"]) != ("/optimizer", result["to"]) or app["problem"]:
                raise Failed(f"the updated app opened on {page} and says {app}")
            pages_answer(base, PAGES)
            if data is not None:
                apis_answer(base)
            passed("the updated app opens on the Optimizer, with every page answering")
            if data is not None and song:
                t0 = time.time()
                result["updated_search"] = search(base, song)
                passed(f"a search on {song} without a compiler ({time.time() - t0:.0f} s)")
        now_user = user_files(updated)
        moved = sorted(name for name, sha in before.items() if now_user.get(name) != sha)
        if moved:
            raise Failed(f"using the updated app changed the user's files: {moved[:10]}")
        passed("using the updated app leaves the user's files as they were")

        run_installer("install", fresh)
        with running(fresh, work, server.url) as (base, page):
            app = json.loads(get(base + "/api/app"))
            if page != "/optimizer" or app["problem"]:
                raise Failed(f"a new install opened on {page} and says {app}")
            pages_answer(base, PAGES)
        passed("a new install starts on the Optimizer")
        if data is not None and song:
            put_user_data(fresh / "app", data)
            with running(fresh, work, server.url) as (base, _page):
                apis_answer(base)
                if search(base, song) != result["updated_search"]:
                    raise Failed("the same search gives other teams on the new install")
            passed("the same search gives the same teams on the new install")
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="old", type=Path, required=True, metavar="ZIP")
    ap.add_argument("--to", dest="new", type=Path, required=True, metavar="ZIP")
    ap.add_argument("--data", type=Path, default=None, help="a test dataset: state/, data/, the dumps")
    ap.add_argument("--work", type=Path, default=None)
    ap.add_argument("--song", default="m0342")
    ap.add_argument("--no-search", action="store_true")
    ap.add_argument("--keep", action="store_true", help="leave the two installs in --work")
    args = ap.parse_args(argv)
    work = (args.work or Path(tempfile.mkdtemp(prefix="hb_rehearsal_"))).resolve()
    if installer.DEFAULT_DIR.resolve() in (work, *work.parents):
        ap.error("--work is the real install")
    if args.work is not None and work.exists():
        if any(work.iterdir()) and not (work / "rehearsal.json").is_file():
            ap.error(f"{work} holds something else than an earlier rehearsal")
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    (work / "rehearsal.json").write_text("{}", "utf8")
    try:
        result = rehearse(args.old, args.new, args.data, work, None if args.no_search else args.song)
    except Failed as exc:
        result = {"failed": str(exc)}
        print("  FAILED", exc, flush=True)
    (work / "rehearsal.json").write_text(json.dumps(result, indent=1), "utf8")
    if not args.keep and "failed" not in result:
        for name in ("updated", "fresh", "user", "shortcuts", "old-installer"):
            shutil.rmtree(work / name, ignore_errors=True)
    print(f"{'REHEARSAL FAILED' if 'failed' in result else 'REHEARSAL OK'}: {work / 'rehearsal.json'}")
    return 1 if "failed" in result else 0


if __name__ == "__main__":
    raise SystemExit(main())
