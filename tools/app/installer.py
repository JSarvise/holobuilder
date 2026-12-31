"""holobuilder-setup.exe: install, update and uninstall the desktop app.

    holobuilder-setup.exe                         install (or reinstall) for this Windows user
    holobuilder-setup.exe --update --pid N --dir D   what the app's "Update" button runs: waits for
                                                  the app to close, swaps the code, reopens it
    holobuilder-setup.exe --uninstall             what Windows' "Apps" runs

One window, the app's own look (ui/setup.html + ui/app.css + the tour): every step written out as
it happens, with its progress. It downloads the LATEST build from api.holobuilder.dev (app/
version.json + the zip it names, sha256-checked), so the exe stays small and never goes stale.

Installs per user, no administrator: %LOCALAPPDATA%\\Programs\\holobuilder\\{runtime,app}, a
Desktop and a Start-menu shortcut, an entry in Windows' Apps list, a copy of itself for updates.
It installs only into a new or empty folder, or over an install of its own, and marks the folder
as its install (MARKER). Uninstalling removes only what an install put there (INSTALLED), and the
folder itself only when the install created it and nothing else is left in it.
An update keeps this PC's data, whatever stops it half-way (`swap`, `recover`): app/state (Settings,
the account's derived files), app/tools/recon/proxy/dumps (the synced data and the art cache),
app/data/owned.json, app/data/gacha. What an installer before 1.0.1 left half-way is put back first.

No secret inside (it is downloaded from a public repo): the user signs in with Google, the server
admin approves them (tools/app/server/hb_auth.py), and this PC gets its own access key, which the app
keeps in app/state/server_api.json. Every release it installs must carry the publisher's
signature (signing.py). For tests: HB_SETUP_TOKEN (an approved key),
HB_SETUP_SHORTCUTS=<dir> (shortcuts there instead of Desktop/Start), HB_SETUP_NO_REGISTRY=1.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import itertools
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path

import system_trust
from setup_exe import OFFICIAL_SERVER, RELEASES_URL

APP = "holobuilder"
FROZEN = getattr(sys, "frozen", False)
HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
UI = HERE / "ui" / "setup.html"
DEFAULT_DIR = Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs")) / APP
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\holobuilder"
PRESERVE = ["app/state", "app/tools/recon/proxy/dumps", "app/data/owned.json", "app/data/gacha"]
SETUP_NAME = "holobuilder-setup.exe"
# The marker says a folder is an install of this app (an uninstall touches no other folder) and
# whether the install created that folder (only then may an uninstall remove it, once empty).
MARKER = ".holobuilder-install.json"
# what an install puts in its folder: the only things an uninstall removes
INSTALLED = ("app", "runtime", SETUP_NAME, MARKER)
WEBVIEW2_KEYS = [
    r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
    r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
]
WEBVIEW2_BOOTSTRAP = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"


def _server_url() -> str:
    """The holobuilder server this installer talks to: HB_SERVER_URL, else the one its build
    baked (build_setup.py, from HB_SERVER_URL at build time), else the official one -- so a
    self-hosted server needs only its own build, no code change."""
    if os.environ.get("HB_SERVER_URL"):
        return os.environ["HB_SERVER_URL"].rstrip("/")
    try:
        import _baked  # noqa: PLC0415

        return getattr(_baked, "SERVER_URL", "") or OFFICIAL_SERVER
    except ImportError:
        return OFFICIAL_SERVER


SERVER_URL = _server_url()

# This installer's own version (the GitHub release line installer-X.Y.Z). The signed
# version.json names the oldest installer still fit to install (`setup_min`, release_channel.py):
# an older exe says so and points at the new one, in an install and in an update. What to download
# is in its `package` alone (`package_of`): the installers before 1.0.1 read it from the top of the
# file and stop there, which is what keeps them from touching an install.
SETUP_VERSION = "1.0.2"


def _vkey(v: str) -> tuple:
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return ()


def setup_outdated(meta: dict) -> str | None:
    """The message for an installer older than the signed `setup_min`, else None."""
    if _vkey(SETUP_VERSION) >= _vkey(meta.get("setup_min", "0")):
        return None
    where = RELEASES_URL if SERVER_URL == OFFICIAL_SERVER else "where you got this installer"
    return (
        f"This installer ({SETUP_VERSION}) is out of date: download the new "
        f"{SETUP_NAME} from {where} and run that one."
    )


def package_of(meta: dict) -> dict:
    """The package a verified version.json names: its url, sha256 and size, all three."""
    package = meta.get("package")
    if (
        not isinstance(package, dict)
        or not isinstance(package.get("url"), str)
        or not re.fullmatch("[0-9a-f]{64}", str(package.get("sha256")))
        or type(package.get("size")) is not int
        or package["size"] <= 0
    ):
        raise Stopped(
            "The holobuilder server does not say which package to install. Nothing was changed: try again later."
        )
    return package


def google_client() -> tuple[str, str]:
    """The Google OAuth DESKTOP client (id, secret). For an installed app Google documents the
    'secret' as not confidential -- PKCE and the 127.0.0.1 redirect are what protect the flow --
    so it may ship inside the public exe (build_setup.py bakes it from state/google_oauth.json)."""
    try:
        import _baked  # noqa: PLC0415

        return _baked.GOOGLE_CLIENT_ID, _baked.GOOGLE_CLIENT_SECRET
    except ImportError:
        conf = json.loads(
            (Path(__file__).resolve().parents[2] / "state" / "google_oauth.json").read_text("utf8")
        )
        return conf["client_id"], conf["client_secret"]


def google_id_token(open_browser=None, timeout: float = 300) -> str:
    """Sign in with Google in the user's own browser; return the ID token (OAuth 2.0 for
    installed apps: authorization code + PKCE + loopback redirect)."""
    import base64  # noqa: PLC0415
    import secrets  # noqa: PLC0415
    import webbrowser  # noqa: PLC0415
    from http.server import BaseHTTPRequestHandler, HTTPServer  # noqa: PLC0415
    from urllib.parse import parse_qs, urlencode, urlparse  # noqa: PLC0415

    cid, csecret = google_client()
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    got: dict = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            q = parse_qs(urlparse(self.path).query)
            if q.get("state", [""])[0] == state:
                got.update({k: v[0] for k, v in q.items()})
            ok = "code" in got
            body = (
                "<h2>Signed in. You can go back to holobuilder setup.</h2>"
                if ok
                else "<h2>Sign-in was not completed. Go back to holobuilder setup and try again.</h2>"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"<body style='font-family:sans-serif;background:#0E0D20;color:#F3F2FF;"
                b"display:grid;place-items:center;height:90vh'>" + body
            )

    srv = HTTPServer(("127.0.0.1", 0), H)
    redirect = f"http://127.0.0.1:{srv.server_address[1]}"
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(
        {
            "client_id": cid,
            "redirect_uri": redirect,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
    )
    (open_browser or webbrowser.open)(url)
    srv.timeout = 1
    deadline = time.time() + timeout
    while "code" not in got and "error" not in got and time.time() < deadline:
        srv.handle_request()
    srv.server_close()
    if "code" not in got:
        raise RuntimeError(f"Google sign-in did not complete ({got.get('error', 'timed out')})")
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=urlencode(
            {
                "code": got["code"],
                "client_id": cid,
                "client_secret": csecret,
                "redirect_uri": redirect,
                "grant_type": "authorization_code",
                "code_verifier": verifier,
            }
        ).encode(),
    )
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 -- google
        return json.loads(r.read())["id_token"]


def post(route: str, doc: dict, token: str = "") -> dict:
    req = urllib.request.Request(
        SERVER_URL + "/" + route,
        data=json.dumps(doc).encode(),
        headers={
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {token}"} if token else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 -- our own host
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        raise RuntimeError(json.loads(exc.read() or b"{}").get("error", str(exc))) from exc


def clean_env(*, reset: bool = False) -> dict:
    """This process's environment without PyInstaller's own variables (_PYI_*, _MEIPASS*).

    Without this, 'Update now' fails with "Failed to load Python DLL ...\\_MEIxxxxxx\\
    python313.dll": the installer is a one-file PyInstaller program, and the app it opens at
    the end of an install inherits its _PYI_* variables; when that app later starts the
    installer again for an update, the new installer's bootloader reads them, takes itself for
    a child of the first one and looks for its DLLs in that one's _MEI folder, gone since it
    exited. `reset` also sets PYINSTALLER_RESET_ENVIRONMENT, PyInstaller's own switch for
    starting a separate PyInstaller program."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI_", "_MEIPASS"))}
    if reset:
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    else:
        env.pop("PYINSTALLER_RESET_ENVIRONMENT", None)
    return env


def set_username(token: str, username: str) -> dict:
    """POST auth/username -> {"ok": True, "username"} or {"ok": False, "error"} (taken, invalid)."""
    try:
        return {"ok": True, **post("auth/username", {"username": username}, token)}
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc)}
    except OSError as exc:
        return {"ok": False, "error": f"the server did not answer ({exc})"}


def me(token: str) -> dict:
    try:
        with get(SERVER_URL, token, "auth/me", 15) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return {"status": "unknown" if exc.code == 401 else "error"}


def saved_token(d: Path, beside: bool = False) -> str:
    """This PC's access key in `d`, or where an interrupted update of it left it. It only reads. `beside`: the
    person has said that what is beside `d` was taken from it."""
    trees = [d]
    with contextlib.suppress(OSError):
        trees += [run / tree for run in runs(d) for tree in (NEW, OLD)]
        trees += [tree for half in half_rescued(d) for tree in _folders(half)]
    if beside:
        trees += [d.parent / LEGACY / tree for tree in (NEW, OLD)]
    for tree in trees:
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            return json.loads((tree / "app" / "state" / "server_api.json").read_text("utf8"))["token"]
    return ""


def get(url: str, token: str, route: str, timeout: int = 30):
    req = urllib.request.Request(url.rstrip("/") + "/" + route, headers={"Authorization": f"Bearer {token}"})
    return urllib.request.urlopen(req, timeout=timeout)  # noqa: S310 -- our own https host


def fetch_bytes(url: str, token: str, route: str, timeout: int = 120) -> bytes:
    with get(url, token, route, timeout) as r:
        return r.read()


def installed_version(d: Path) -> str | None:
    try:
        return (d / "app" / "tools" / "app" / "VERSION").read_text("utf8").strip()
    except OSError:
        return None


def free_gb(d: Path) -> float:
    p = d
    while not p.exists():
        p = p.parent
    return shutil.disk_usage(p).free / 1e9


# ------------------------------------------------------------------ changing an install in place
# One rule: nothing here ever deletes, or leaves where something else deletes, the only copy of
# something of the user's; and there is never an app that can be opened without its data.
#
# One installer works at a time (`only_one`), and everything it does is in the install's own folder.
# Things move by renaming inside one disk, which either happens or does not. `swap` takes runtime/
# away first (the shortcut opens its pythonw.exe, so from then on there is nothing to open), then app/
# with the data inside, passes the data to the new app, and puts the new app and, last, its runtime in
# place. A step that fails is undone. One that is cut short (a power cut, a killed installer) is settled
# by the next run from what is on the disk, before it does anything else (`recover`), runtime/ last.
#
# The installers before 1.0.1 moved the data to a folder beside the install and deleted that folder on
# their next run. What they left there belongs to the install it was taken from: it is read whole,
# renamed into RESCUED, which nothing deletes, and a checked copy of it is put in the app. Whatever
# cannot be read, or is not known to be this install's, stops all of it with everything where it was.

RUNS = ".update"  # in the install: one folder for each run
RESCUED = "rescued-data"  # in the install, for good: the user's data as it was found outside the app
LEGACY = f".{APP}-setup"  # beside the install: where the installers before 1.0.1 worked
UNPACKED, NEW, OLD = "unpacked", "new", "old"  # in a run; "new" is a whole package, and only then so called
FINISHED = "finished"  # in a run that has nothing to put in order any more
WINDOW_DATA = "app/state/webview"  # the browser storage of the app's window (launcher.main)
PARTS = ("runtime", "app")  # in the order they go away; they come back in the opposite one
LAUNCHER = "app/tools/app/launcher.py"
RENAME_TRIES, RENAME_WAIT_S = 10, 0.5  # an antivirus or an indexer lets go of a file in a moment
CLOSE_WAIT_S = 120  # what an update gives the app's helpers to finish after its window closed
HAND_WAIT_S = 15  # the same when it is opened by hand: the window's browser takes seconds on a busy PC
EXPLORER_WAIT_S = 20  # for File Explorer's windows to leave the install's folders
LOCK = "Global\\holobuilder-setup"
LOCK_WAIT_S = 3.0


class Stopped(RuntimeError):
    """Nothing is lost and there is something to do about it: the message is for the person."""


class Whose(Stopped):
    """There is data of an interrupted update, and only the person knows which install it was."""


IN_USE = (
    "Windows did not let holobuilder's folder be changed, because something is using it. Close "
    "holobuilder and every File Explorer window, let any antivirus scan or backup finish, and try again. If it "
    "happens again, restart the PC. Your data is safe."
)
STILL_OPEN = (
    "holobuilder is still open, or finishing a search or a refresh. Close it, wait a minute and try "
    "again; if it is closed already, restart the PC. Nothing was changed."
)
NO_LOCK = (
    "Windows did not let setup make sure that no other one is working: another Windows user of this PC may have one "
    "open. Nothing was changed. Close it, or restart the PC, and try again."
)
UNSEEN = (
    "Something in holobuilder's folder could not be looked at, so it is not sure that all your data would be kept. "
    "Nothing was changed. Close whatever may be using it and try again."
)
BUSY = (
    "Another holobuilder setup is open. Let it finish, close it, and try again here. This one has changed "
    "nothing."
)


def _long(path: Path | str) -> str:
    """`path` as Windows takes it whatever its length (the browser storage of the app's window is deep)."""
    full = os.path.abspath(path)
    if sys.platform != "win32" or full.startswith("\\\\?\\"):
        return full
    return "\\\\?\\UNC\\" + full[2:] if full.startswith("\\\\") else "\\\\?\\" + full


def there(path: Path) -> os.stat_result | None:
    """What is at `path` (a link itself, not where it goes); None only when nothing is. The standard
    `exists` and `is_file` also say no when Windows does not let them look: that is an OSError here."""
    try:
        return os.lstat(_long(path))
    except (FileNotFoundError, NotADirectoryError):
        return None


def names(folder: Path) -> list[str]:
    """What is in `folder`, sorted; nothing when there is no such folder."""
    return sorted(os.listdir(_long(folder))) if there(folder) else []


def has_app(tree: Path) -> bool:
    found = there(tree / LAUNCHER)
    return found is not None and stat.S_ISREG(found.st_mode)


def _kind(about: os.stat_result) -> str:
    """ "folder", "file" or "link": anything that stands for another place (a junction, a symbolic link)."""
    surrogate = getattr(about, "st_reparse_tag", 0) & 0x20000000  # Windows' bit for "stands for another"
    if stat.S_ISLNK(about.st_mode) or surrogate:
        return "link"
    return "folder" if stat.S_ISDIR(about.st_mode) else "file"


def only_real_folders(tree: Path) -> None:
    """Stopped when something of the user's in `tree`, or a folder on the way to it, is a link. What a link
    leads to does not move with it, and can be in what an update deletes. OSError when it cannot be seen."""

    def look(full: str) -> None:
        kind = _kind(os.lstat(full))
        if kind == "link":
            raise Stopped(
                f"{full.removeprefix(chr(92) * 2 + '?' + chr(92))} is a link to another place, and an update cannot "
                "be sure that what it leads to is kept. Nothing was changed. Put the real folder there, with what "
                "it has inside, in place of the link, and try again."
            )
        if kind == "folder":
            with os.scandir(full) as inside:
                for entry in inside:
                    look(entry.path)

    for rel in PRESERVE:
        above = [tree / part for part in reversed(Path(rel).parents) if part.parts]
        for folder in above:
            about = there(folder)
            if about and _kind(about) == "link":
                look(_long(folder))
        if there(tree / rel):
            look(_long(tree / rel))


def user_data(tree: Path) -> list[str]:
    """What `tree` (an install, or a folder laid out as one) has of the user's."""
    return [rel for rel in PRESERVE if there(tree / rel)]


# ---- one at a time
_lock_holder: int | None = None  # the thread of this process that has the lock
_other_systems = threading.Lock()


def _take_lock() -> Callable[[], object] | None:
    """The PC-wide lock -> what lets go of it, or None when another has it. Windows lets go of it by
    itself when the process that has it ends, whatever way."""
    if sys.platform != "win32":
        return _other_systems.release if _other_systems.acquire(timeout=LOCK_WAIT_S) else None
    from ctypes import wintypes  # noqa: PLC0415

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.ReleaseMutex.argtypes = k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k32.CreateMutexW(None, False, LOCK)
    if not handle:
        raise Stopped(f"{NO_LOCK} (Windows error {ctypes.get_last_error()})")
    got = k32.WaitForSingleObject(handle, int(LOCK_WAIT_S * 1000))
    if got in (0, 0x80):  # got it, also when the one that had it died
        return lambda: (k32.ReleaseMutex(handle), k32.CloseHandle(handle))
    error = ctypes.get_last_error()
    k32.CloseHandle(handle)
    if got == 0x102:  # another has it
        return None
    raise Stopped(f"{NO_LOCK} (Windows error {error})")


@contextlib.contextmanager
def only_one() -> Iterator[None]:
    """Nothing is looked at or changed outside this: what one installer sees would not be so when it
    acts on it if another one were at work. Stopped when one is."""
    global _lock_holder
    release = None if _lock_holder == threading.get_ident() else _take_lock()
    if release is None:
        raise Stopped(BUSY)
    _lock_holder = threading.get_ident()
    try:
        yield
    finally:
        _lock_holder = None
        release()


def _locked() -> None:
    if _lock_holder != threading.get_ident():
        raise RuntimeError("an install is only changed inside only_one()")


# ---- moving
def rename(src: Path, dst: Path) -> None:
    """Move `src` to `dst` on the same disk in one step, or not at all; never over something."""
    _locked()
    if there(dst):
        raise FileExistsError(f"{dst} is already there")
    os.makedirs(_long(dst.parent), exist_ok=True)
    for attempt in range(RENAME_TRIES):
        try:
            os.rename(_long(src), _long(dst))
            return
        except PermissionError:
            if attempt == RENAME_TRIES - 1:
                raise
            time.sleep(RENAME_WAIT_S)


def _free(folder: Path, name: str, *, also: str = "") -> Path:
    """A name in `folder` that nothing has."""
    taken = set(names(folder))
    return folder / next(
        n for i in itertools.count(1) if (n := f"{name}-{i}") not in taken and n + also not in taken
    )


def new_run(d: Path) -> Path:
    """An empty folder in the install to work in."""
    _locked()
    run = _free(d / RUNS, "run")
    os.makedirs(_long(run))
    return run


def runs(d: Path) -> list[Path]:
    """The runs that may have been cut short. At most one was: the next one begins by finishing it."""
    found = [d / RUNS / name for name in names(d / RUNS) if name.startswith("run-")]
    return [run for run in found if not there(run / FINISHED)]


def untouched(run: Path) -> bool:
    """Whether no step of a `swap` is done in `run`: there is nothing of the install in it."""
    if any(there(run / OLD / part) for part in PARTS):
        return False
    return not there(run / NEW) or all(there(run / NEW / part) for part in PARTS)


def retire(run: Path) -> None:
    """Nothing in `run` is needed any more: say so in it, which must be possible, and delete it if it is."""
    _locked()
    write_whole(run / FINISHED, "")
    clear(run.parent.parent)


def clear(d: Path) -> None:
    """Delete the finished runs, and never something of the user's. Each is renamed first, so that one half
    deleted is not taken for one that was cut short. What Windows keeps in use waits for the next time."""
    _locked()
    with contextlib.suppress(OSError):
        for name in names(d / RUNS):
            if name.startswith("run-") and there(d / RUNS / name / FINISHED):
                rename(d / RUNS / name, _free(d / RUNS, "trash"))
        for trash in _folders(d / RUNS):
            if trash.name.startswith("trash-") and not any(map(user_data, (trash, *_folders(trash)))):
                shutil.rmtree(_long(trash), ignore_errors=True)
        os.rmdir(_long(d / RUNS))  # only when empty


def _folders(folder: Path) -> list[Path]:
    return [folder / name for name in names(folder)]


def _nothing_opened(d: Path) -> None:
    """With the runtime away nothing more can be opened from it, and what was opened just before is seen:
    Windows lets a folder be renamed with a program of its own running, which goes on saying the path it had."""
    if running_in(d / "runtime"):
        raise OSError("holobuilder was opened just now")


def swap(d: Path, run: Path) -> None:
    """Put the package in `run`/new in `d`'s place with `d`'s user data inside, and leave what was there
    in `run`/old without it. Either all of it or, after a failure, none: every step is undone."""
    _locked()
    try:
        only_real_folders(d)
    except OSError as exc:
        raise Stopped(f"{UNSEEN} ({exc})") from exc
    new, old = run / NEW, run / OLD
    done: list[tuple[Path, Path]] = []

    def step(src: Path, dst: Path) -> None:
        rename(src, dst)
        done.append((src, dst))

    try:
        for part in PARTS:
            if there(d / part):
                step(d / part, old / part)
                _nothing_opened(d)
        for i, rel in enumerate(user_data(old)):
            if there(new / rel):  # the package's own, if it ever brings one
                step(new / rel, run / "shipped" / str(i))
            step(old / rel, new / rel)
        for part in reversed(PARTS):
            step(new / part, d / part)
    except OSError as exc:
        try:
            for src, dst in reversed(done):
                rename(dst, src)
        except OSError as stuck:
            raise Stopped(f"{IN_USE} (It could not be put back yet; the next run does: {stuck})") from stuck
        raise Stopped(f"{IN_USE} ({exc})") from exc


# ---- what an interrupted run left
def _settle(d: Path, run: Path) -> Path | None:
    """An interrupted `swap`, finished when only the runtime was missing and undone otherwise, except
    for the runtime. -> the one that goes with the app that is in place."""
    new, old = run / NEW, run / OLD
    if there(new / "runtime") and not there(new / "app") and there(d / "app"):
        return new / "runtime"
    if there(old / "app") and (there(new / "app") or not there(d / "app")):
        for rel in user_data(new):
            rename(new / rel, old / rel)
        _out_of_the_way(d, "app")
        rename(old / "app", d / "app")
    return old / "runtime" if there(old / "runtime") else None


def _out_of_the_way(d: Path, part: str) -> None:
    """Something put a `part` where the install's own goes back to: it is kept."""
    if there(d / part):
        rename(d / part, _free(d / RESCUED, "was-in-the-way") / part)


def index(path: Path) -> dict[str, tuple[str, int, str]]:
    """{path inside: (what it is, its length, its SHA-256)} of everything in `path`, read whole. An
    OSError for anything that cannot be, a link included: never an answer with something missing."""
    found: dict[str, tuple[str, int, str]] = {}

    def look(full: str, rel: str) -> None:
        kind = _kind(os.lstat(full))
        if kind == "folder":
            found[rel] = ("folder", 0, "")
            for name in sorted(os.listdir(full)):
                look(os.path.join(full, name), f"{rel}/{name}" if rel else name)
        elif kind == "file":
            h, length = hashlib.sha256(), 0
            with open(full, "rb") as f:
                while block := f.read(1 << 20):
                    h.update(block)
                    length += len(block)
            found[rel] = ("file", length, h.hexdigest())
        else:
            raise OSError(f"{full} is a link to another place")

    look(_long(path), "")
    return found


def _much(copy: dict[str, tuple[str, int, str]]) -> tuple[int, int]:
    """How much a copy has: files, then bytes."""
    files = [length for what, length, _sha in copy.values() if what == "file"]
    return len(files), sum(files)


def _copy(src: Path, dst: Path, have: dict[str, tuple[str, int, str]]) -> None:
    """Copy `src`, whose index is `have`, and read the copy back."""
    for rel, (what, _length, _sha) in have.items():
        a, b = (_long(p / rel if rel else p) for p in (src, dst))
        os.makedirs(os.path.dirname(b), exist_ok=True)
        if what == "folder":
            os.makedirs(b, exist_ok=True)
        else:
            shutil.copy2(a, b)
    if index(dst) != have:
        raise OSError(f"the copy of {src} is not the same as the original")


def legacy(d: Path) -> Path | None:
    """The folder where an installer before 1.0.1 left an update half-way, with data in it."""
    work = d.parent / LEGACY
    return work if any(user_data(work / tree) for tree in (NEW, OLD)) else None


def half_rescued(d: Path) -> list[Path]:
    return [d / RESCUED / name for name in names(d / RESCUED) if name.endswith(".partial")]


def interrupted(d: Path) -> bool:
    """Whether something of `d` itself is waiting for `recover`."""
    waiting = [run / tree / part for run in runs(d) for tree in (NEW, OLD) for part in PARTS]
    return bool(half_rescued(d)) or (any(there(p) for p in waiting) and not all(there(d / p) for p in PARTS))


def whole(d: Path) -> bool:
    """Whether `d` has an app to open, with the runtime that came with it. An old installer that was stopped at
    its last steps left the new app without its runtime, or with the one before: until this one installs."""
    if not has_app(d) or not there(d / "runtime"):
        return False
    beside = d.parent / LEGACY / NEW
    return bool(_marker(d).get("setup")) or not (there(beside / "runtime") and not there(beside / "app"))


def _disk(path: Path) -> int:
    while not there(path):
        path = path.parent
    return os.stat(_long(path)).st_dev


def _bring_back(d: Path, work: Path | None, held: list[Path]) -> str:
    """The user's data from the folder of an old installer (or from a rescue that was cut short): all of
    it to RESCUED by renaming, and the fullest copy of each thing in the app, copied and checked. What was
    in the app in its place goes to RESCUED too. -> where, for the person."""
    half = half_rescued(d)
    rescue = half[0] if half else _free(d / RESCUED, time.strftime("%Y-%m-%d"), also=".partial")
    if not half:
        rescue = rescue.with_name(rescue.name + ".partial")
    trees = [d, *(tree for part in half for tree in _folders(part))]
    outside = [work / NEW, work / OLD] if work else []
    try:
        # everything is read before anything is moved
        for tree in (*trees, *outside):
            only_real_folders(tree)
        copies = {t / rel: index(t / rel) for t in (*trees, *outside) for rel in user_data(t)}
    except OSError as exc:
        raise Stopped(
            f"Your data from an update that stopped half-way could not be read whole ({exc}). Nothing was "
            "changed: every copy is where it was. Close whatever may be using it and try again."
        ) from exc
    best: dict[str, Path] = {}
    for rel in PRESERVE:
        have = [t / rel for t in (*trees, *outside) if t / rel in copies]
        if have:
            best[rel] = max(have, key=lambda p: _much(copies[p]))  # as much in both: the one in the app
    need = sum(_much(copies[p])[1] for rel, p in best.items() if p != d / rel) / 1e9 + 0.2
    elsewhere = work is not None and _disk(work) != _disk(d)  # then it cannot be renamed into the install
    if elsewhere:
        need += sum(_much(copies[t / rel])[1] for t in outside for rel in user_data(t)) / 1e9
    if free_gb(d) < need:
        raise Stopped(
            f"Putting your data back takes {need:.1f} GB and there are {free_gb(d):.1f} GB free. Nothing was "
            "changed: every copy is where it was. Make some room and try again."
        )
    if there(d / MARKER) is None:
        created = there(d) is None
        os.makedirs(_long(d), exist_ok=True)
        write_marker(d, created)
    run = new_run(d)
    if there(d / "runtime"):  # nothing to open until the data is back
        rename(d / "runtime", run / OLD / "runtime")
        held.append(run / OLD / "runtime")
        _nothing_opened(d)
    for tree in outside:
        into = _free(rescue, f"left-in-{tree.name}")
        for rel in user_data(tree):
            copies[into / rel] = have_it = copies.pop(tree / rel)
            if elsewhere:
                _copy(tree / rel, into / rel, have_it)
            else:
                rename(tree / rel, into / rel)
            if best[rel] == tree / rel:
                best[rel] = into / rel
    if elsewhere and work is not None:
        # all of it is in the install now, and that name is one the old installers delete
        rename(work, _free(work.parent, f"{LEGACY}-{RESCUED}"))
    replaced = _free(rescue, "was-in-the-app")
    for i, (rel, source) in enumerate(best.items()):
        if source == d / rel:
            continue
        _copy(source, run / f"copy-{i}", copies[source])
        if there(d / rel):
            rename(d / rel, replaced / rel)
        rename(run / f"copy-{i}", d / rel)
    files, size = map(sum, zip(*(_much(copies[p]) for p in best.values()), strict=True))
    write_whole(
        rescue / "READ ME.txt",
        "An update of holobuilder stopped half-way and your data was not all in the app.\n"
        f"It is in the app again ({files} files, {size} bytes), and this folder keeps every copy there was,\n"
        "as it was found:\n\n"
        "  left-in-...      what the interrupted update had taken out of the app\n"
        "  was-in-the-app   what was in the app in its place (made since), if it was different\n\n"
        "Nothing deletes this folder. Once you have seen that your cards, your pulls and your settings\n"
        "are in the app, you can delete it yourself.\n",
    )
    done = rescue.with_name(rescue.name.removesuffix(".partial"))
    rename(rescue, done)
    return (
        f"Your data is back in the app ({files} files, checked). Every copy that was found is also in {done}"
    )


def recover(d: Path, mine: bool | None = None) -> list[str]:
    """Settle what an interrupted install or update left of `d`, before anything else is done: its app, its
    data and, last, its runtime. Safe to be interrupted itself. `mine`: the person's answer to `Whose`:
    nothing beside the install is used without a yes. -> what to tell the person."""
    _locked()
    try:
        work = None if mine is False else legacy(d)
        if work and mine is None:  # nothing in it says which install it was taken from
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.stat(_long(work)).st_mtime))
            raise Whose(
                f"{work} has the data of an update that stopped half-way ({when}). Was it taken from the "
                f"holobuilder in {d}? Say yes only if this is the one that was being updated."
            )
        held = [runtime for run in runs(d) if (runtime := _settle(d, run))]
        notes = [_bring_back(d, work, held)] if work or half_rescued(d) else []
        if held and not there(d / "runtime"):
            rename(held[0], d / "runtime")
        for run in runs(d):
            retire(run)
        clear(d)
    except OSError as exc:
        raise Stopped(
            f"What an earlier update left could not be put in order yet ({exc}). Nothing was deleted: close "
            "holobuilder and whatever may be using its folder, and try again."
        ) from exc
    return notes


def write_whole(path: Path, text: str) -> None:
    """Write a small file so that it is never there half written, through a file of its own: whatever else is
    in the folder is not written over, whatever its name."""
    os.makedirs(_long(path.parent), exist_ok=True)
    fd, part = tempfile.mkstemp(prefix=path.name + ".", suffix=".part", dir=_long(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf8") as f:
            f.write(text)
        os.replace(part, _long(path))
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(part)
        raise


# ---- what is running
def _programs() -> dict[int, str]:
    """{process: its program} of every process this user may ask about."""
    if sys.platform != "win32":
        return {}
    from ctypes import wintypes  # noqa: PLC0415

    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    pids, size = (wintypes.DWORD * 16384)(), wintypes.DWORD()
    if not k32.K32EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(size)):
        raise Stopped("Windows did not say what is running, so it is not known whether holobuilder is closed")
    name, found = ctypes.create_unicode_buffer(32768), {}
    for pid in pids[: size.value // ctypes.sizeof(wintypes.DWORD)]:
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        length = wintypes.DWORD(len(name))
        if k32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(length)):
            found[int(pid)] = os.path.normcase(name.value)
        k32.CloseHandle(handle)
    found.pop(os.getpid(), None)
    return found


def _within(folder: Path) -> tuple[str, ...]:
    """What the path of anything in `folder` begins with, as it is written and as Windows resolves it."""
    return tuple(
        {os.path.normcase(f(folder)).rstrip("\\") + "\\" for f in (os.path.abspath, os.path.realpath)}
    )


def running_in(folder: Path) -> list[int]:
    """The processes whose program is in `folder`: with an install's runtime/, the app's window, its
    engine and what the engine started (a search's workers, a refresh, the event's borders). Windows
    does not end those with the engine."""
    inside = _within(folder)
    return [pid for pid, program in _programs().items() if program.startswith(inside)]


def _arguments(pid: int) -> list[str]:
    """What a process of this user was started with; nothing when Windows does not say."""
    from ctypes import wintypes  # noqa: PLC0415

    class Text(ctypes.Structure):
        _fields_ = [("size", wintypes.USHORT), ("room", wintypes.USHORT), ("at", ctypes.c_void_p)]

    k32, shell32 = ctypes.WinDLL("kernel32"), ctypes.WinDLL("shell32")
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    query = ctypes.WinDLL("ntdll").NtQueryInformationProcess
    query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p]
    split = shell32.CommandLineToArgvW
    split.restype, split.argtypes = ctypes.c_void_p, [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return []
    answer = ctypes.create_string_buffer(0x10000 + ctypes.sizeof(Text))  # the longest there can be
    failed = query(handle, 60, answer, len(answer), None)  # ProcessCommandLineInformation
    k32.CloseHandle(handle)
    line = Text.from_buffer(answer)
    if failed or not line.at or not line.size:
        return []
    count = ctypes.c_int()
    found = split(ctypes.wstring_at(line.at, line.size // 2), ctypes.byref(count))
    if not found:
        return []
    args = list((wintypes.LPWSTR * count.value).from_address(found))
    k32.LocalFree(found)
    return args


def browsers_in(folder: Path) -> list[int]:
    """The WebView2 processes that keep their data in `folder`. The program is Windows' own, one for every app
    that has it, this installer included: what says whose each one is is the folder it was given."""
    option, inside, found = "--user-data-dir=", _within(folder), []
    for pid, program in _programs().items():
        if os.path.basename(program) != "msedgewebview2.exe":
            continue
        given = [Path(arg[len(option) :]) for arg in _arguments(pid) if arg.lower().startswith(option)]
        if any(path.startswith(inside) for data in given for path in _within(data)):
            found.append(pid)
    return found


def other_setups() -> list[int]:
    """Other copies of the installer that are open. The ones before 1.0.1 know nothing of the lock, and
    one of them can be waiting with its "Try again"."""
    if not FROZEN:
        return []
    me = {os.path.normcase(f(sys.executable)) for f in (os.path.abspath, os.path.realpath)}
    stem = Path(SETUP_NAME).stem
    return [
        pid
        for pid, program in _programs().items()
        if os.path.basename(program).startswith(stem) and program not in me
    ]


def wait_closed(d: Path, seconds: float) -> None:
    """Until nothing runs from the install, the browser of the app's window included, which goes on for a
    moment after it; Stopped when something still does. It ends no process: a refresh cut short is the
    person's to decide."""
    deadline = time.monotonic() + seconds
    while running_in(d / "runtime") or browsers_in(d / WINDOW_DATA):
        if time.monotonic() >= deadline:
            raise Stopped(STILL_OPEN)
        time.sleep(1.0)


OPEN_WINDOWS = "(New-Object -ComObject Shell.Application).Windows()"  # each tab is one of them


def explorer_command(d: Path, windows: str = OPEN_WINDOWS) -> list[str]:
    """What takes the `windows` that show app/ or runtime/, or something inside, to `d` itself, and waits for
    them to be there. It closes none, and one that shows anything else is only looked at."""
    parts = ", ".join(ps_quote(path) for part in PARTS for path in _within(d / part))
    script = (
        f"$parts = @({parts}); "
        "function Test-Inside($w) { try { $at = $w.Document.Folder.Self.Path.TrimEnd('\\') + '\\' } "
        "catch { return $false }; foreach ($p in $parts) "
        "{ if ($at.StartsWith($p, [StringComparison]::OrdinalIgnoreCase)) { return $true } }; return $false } "
        f"$moved = @(foreach ($w in {windows}) {{ if (Test-Inside $w) "
        f"{{ try {{ [void]$w.Navigate({ps_quote(os.path.abspath(d))}); $w }} catch {{ }} }} }}); "
        "for ($i = 0; $i -lt 30 -and @($moved | Where-Object { Test-Inside $_ }).Count; $i++) "
        "{ Start-Sleep -Milliseconds 100 }"
    )
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]


def leave_folders(d: Path) -> None:
    """Take File Explorer out of app/ and runtime/: Windows does not let a folder be renamed while a window
    shows one inside it. When it cannot be done, the update goes on and `swap` says what is in use."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            explorer_command(d),
            check=False,
            capture_output=True,
            timeout=EXPLORER_WAIT_S,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


def webview2_ok() -> bool:
    import winreg  # noqa: PLC0415

    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for key in WEBVIEW2_KEYS:
            try:
                with winreg.OpenKey(root, key) as k:
                    if winreg.QueryValueEx(k, "pv")[0] not in ("", "0.0.0.0"):
                        return True
            except OSError:
                continue
    return False


def ensure_webview2() -> None:
    """Windows 11 ships WebView2; an old Windows 10 may not. Microsoft's own bootstrapper then
    (its own window, its own progress) before ours can open."""
    if webview2_ok():
        return
    exe = Path(tempfile.mkdtemp(prefix="holobuilder-")) / "MicrosoftEdgeWebview2Setup.exe"
    with urllib.request.urlopen(WEBVIEW2_BOOTSTRAP, timeout=60) as r:  # noqa: S310 -- microsoft.com
        exe.write_bytes(r.read())
    subprocess.run([str(exe), "/install"], check=False)


def ps_quote(s: str) -> str:
    """`s` as a PowerShell string that is taken as it is. The typographic quotes, which a folder's name can
    have, close one just as the straight one does; doubled, each of them stands for itself."""
    return "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", s) + "'"


def is_install(d: Path) -> bool:
    """`d` holds an install of this app: its marker, or (an install made before the marker
    existed) the app's launcher where an install puts it, or the installer's copy beside the
    runtime when an old update took the app away and stopped. An OSError when it cannot be seen."""
    if there(d / MARKER) or has_app(d):
        return True
    return bool(there(d / SETUP_NAME) and there(d / "runtime" / "pythonw.exe"))


def install_target_problem(d: Path) -> str | None:
    """Why `d` cannot take an install, or None. A folder that already holds other things and is
    not an install of this app belongs to someone else: an install would move its `app` and
    `runtime` aside, and the uninstall would then treat the folder as its own."""
    ours = {RUNS, RESCUED, SETUP_NAME}  # what can be left of an install that was removed
    if set(names(d)) - ours and not is_install(d):
        return f"{d} is not empty and holds no holobuilder install: choose an empty or a new folder"
    return None


def _marker(d: Path) -> dict:
    try:
        found = json.loads((d / MARKER).read_text("utf8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def created_dir(d: Path) -> bool:
    """Whether the install created `d` (an install made before the marker: yes, the folder
    carries the installer's own name)."""
    return bool(_marker(d).get("created_dir", True))


def write_marker(d: Path, created: bool, *, done: bool = False) -> None:
    """Mark `d` as this app's install; a reinstall keeps the first install's `created_dir`. `done`: all of it
    is in place, and by which installer (`whole`)."""
    if there(d / MARKER):
        created = created_dir(d)
    setup = SETUP_VERSION if done else _marker(d).get("setup")
    write_whole(d / MARKER, json.dumps({"app": APP, "created_dir": created, "setup": setup}, indent=1))


def removal_command(exe: Path, folder: Path | None) -> list[str]:
    """What deletes the installer exe once this process has exited (a running program cannot
    delete itself), then `folder` only if it is empty. Each path reaches PowerShell as a
    single-quoted literal, nothing recurses, and no shell parses the command line."""
    script = (
        f"Start-Sleep -Seconds 5; Remove-Item -LiteralPath {ps_quote(str(exe))} -Force "
        "-ErrorAction SilentlyContinue"
    )
    if folder is not None:
        f = ps_quote(str(folder))
        script += (
            f"; if (-not (Get-ChildItem -LiteralPath {f} -Force -ErrorAction SilentlyContinue)) "
            f"{{ Remove-Item -LiteralPath {f} -ErrorAction SilentlyContinue }}"
        )
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]


def make_shortcut(lnk: Path, target: Path, args: str, workdir: Path, icon: Path) -> None:
    lnk.parent.mkdir(parents=True, exist_ok=True)
    script = (
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({ps_quote(str(lnk))});"
        f"$s.TargetPath={ps_quote(str(target))};$s.Arguments={ps_quote(args)};"
        f"$s.WorkingDirectory={ps_quote(str(workdir))};$s.IconLocation={ps_quote(str(icon) + ',0')};"
        f"$s.Description='holobuilder';$s.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        check=True,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def shortcut_dirs() -> list[Path]:
    if os.environ.get("HB_SETUP_SHORTCUTS"):
        return [Path(os.environ["HB_SETUP_SHORTCUTS"])]
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf)  # CSIDL_DESKTOPDIRECTORY
    desktop = Path(buf.value)
    start = Path(os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs"))
    return [desktop, start]


def register(d: Path, version: str) -> None:
    if os.environ.get("HB_SETUP_NO_REGISTRY") == "1":
        return
    import winreg  # noqa: PLC0415

    size_kb = 0  # shown in Windows' list: a file that cannot be seen does not count
    for where, _folders_in, files in os.walk(d):
        for name in files:
            with contextlib.suppress(OSError):
                size_kb += os.path.getsize(os.path.join(where, name)) // 1024
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
        for name, kind, val in [
            ("DisplayName", winreg.REG_SZ, "holobuilder"),
            ("DisplayVersion", winreg.REG_SZ, version),
            ("Publisher", winreg.REG_SZ, "holobuilder"),
            ("InstallLocation", winreg.REG_SZ, str(d)),
            ("DisplayIcon", winreg.REG_SZ, str(d / "app" / "tools" / "app" / "ui" / "app.ico")),
            ("UninstallString", winreg.REG_SZ, f'"{d / SETUP_NAME}" --uninstall'),
            ("EstimatedSize", winreg.REG_DWORD, size_kb),
            ("NoModify", winreg.REG_DWORD, 1),
            ("NoRepair", winreg.REG_DWORD, 1),
        ]:
            winreg.SetValueEx(k, name, 0, kind, val)


def unregister() -> None:
    if os.environ.get("HB_SETUP_NO_REGISTRY") == "1":
        return
    import winreg  # noqa: PLC0415

    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except OSError:
        pass


def registered_dir() -> Path | None:
    import winreg  # noqa: PLC0415

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
            return Path(winreg.QueryValueEx(k, "InstallLocation")[0])
    except OSError:
        return None


def wait_pid(pid: int, timeout: float = 60) -> None:
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if h:
        k32.WaitForSingleObject(h, int(timeout * 1000))
        k32.CloseHandle(h)


def install_dir(explicit: str | None) -> Path:
    """Where this run works: --dir; else the folder of THIS exe when it is an installed copy
    (the app's Update button and Windows' uninstall run that copy); else the registered
    install; else the default. Without the second rule an update run with the registry off
    would go to the default folder and install a second copy there."""
    if explicit:
        return Path(explicit)
    me = Path(sys.executable).resolve().parent if FROZEN else None
    if me is not None and is_install(me):  # its marker, when an interrupted update took the app away
        return me
    return registered_dir() or DEFAULT_DIR


class Api:
    def __init__(self, mode: str, pid: int | None, folder: str | None = None) -> None:
        self._window = None
        self.mode, self.pid = mode, pid
        self.dir = str(install_dir(folder))
        self._mine: bool | None = None  # the person's answer to `Whose`
        # this PC's access key: an existing install's, or the one sign-in gets (never baked). Nothing
        # is changed until a run has the lock
        self._signed = ""  # the key this window's sign-in got
        self._token = self._key()
        self._named, self._username = threading.Event(), ""

    def _emit(self, **ev) -> None:
        if self._window is not None:
            self._window.evaluate_js(f"window.hb && hb.progress({json.dumps(ev)})")

    def _key(self) -> str:
        """The access key to use with the folder that is chosen now: looked for again whenever it changes."""
        mine = saved_token(Path(self.dir), beside=self._mine is True)
        return os.environ.get("HB_SETUP_TOKEN") or self._signed or mine

    def local(self) -> dict:
        """What there is to see on this PC, without asking anyone."""
        d = Path(self.dir)
        return {
            "mode": self.mode,
            "dir": self.dir,
            "installed": installed_version(d),
            "free_gb": round(free_gb(d), 1),
            "default_dir": str(DEFAULT_DIR),
            **self._left(),
        }

    def info(self) -> dict:
        """`local` and what the server says. Without it, what is local is all the same."""
        self._token = self._key()
        latest, error = None, None
        try:
            status = me(self._token)["status"] if self._token else "signed-out"
        except (OSError, ValueError, KeyError) as exc:
            status, error = "offline", f"the holobuilder server did not answer ({exc})"
        if status == "approved":
            try:
                with get(SERVER_URL, self._token, "app/version.json", 15) as r:
                    latest = json.loads(r.read())
            except Exception as exc:  # noqa: BLE001 -- shown, with a retry
                error = f"the holobuilder server did not answer ({exc})"
        if latest:
            error = setup_outdated(latest) or error
        return {
            **self.local(),
            "latest": latest,
            "download": ((latest or {}).get("package") or {}).get("size"),
            "error": error,
            "status": status,
        }

    def _left(self) -> dict:
        """Whether an update of this install stopped half-way (`unfinished`: there is something to put back), and
        whether there is no whole app in it (`broken`), as far as can be seen."""
        d = Path(self.dir)
        try:
            unfinished = interrupted(d) or (self._mine is not False and legacy(d) is not None)
            return {"unfinished": unfinished, "broken": is_install(d) and not whole(d)}
        except OSError:
            return {"unfinished": True, "broken": False}

    def sign_in(self) -> dict:
        threading.Thread(target=self._sign_in, name="sign-in", daemon=True).start()
        return {"ok": True}

    def _sign_in(self) -> None:
        try:
            self._emit(step="auth", state="browser")
            r = post("auth/register", {"id_token": google_id_token(), "app": "setup"})
            self._token = self._signed = r["token"]
            # a username before anything else: the admin approves people by it, and Google's
            # name (the person's real one) is not kept
            if "username" in r and not r["username"] and r["status"] != "revoked":
                self._named.clear()
                self._emit(step="auth", state="username")
                self._named.wait()
                r = {**r, "username": self._username, "name": self._username}
            self._emit(step="auth", state=r["status"], name=r["name"], email=r["email"])
            while r["status"] == "pending":  # the admin approves; ask every 10 s
                time.sleep(10)
                r = {**r, **me(self._token)}
            if r["status"] == "approved":
                self.info()
            self._emit(step="auth", state=r["status"], name=r.get("name"), email=r.get("email"))
        except Exception as exc:  # noqa: BLE001
            self._emit(step="auth", state="error", message=str(exc))

    def set_username(self, username: str) -> dict:
        r = set_username(self._token, username)
        if r["ok"]:
            self._username = r["username"]
            self._named.set()
        return r

    def choose_dir(self) -> str | None:
        import webview  # noqa: PLC0415

        got = self._window.create_file_dialog(webview.FOLDER_DIALOG, directory=str(Path(self.dir).parent))
        if got:
            p = Path(got[0])
            self.dir = str(p if p.name.lower() == APP else p / APP)
            self._mine = None  # the answer, and the key, were about the other folder
            self._token = self._key()
        return self.dir

    def run(self) -> dict:
        threading.Thread(target=self._run, name="setup", daemon=True).start()
        return {"ok": True}

    def put_back(self, mine: bool | None = None) -> dict:
        """Only what an interrupted update left: no server, no account, no new version. `mine`: the
        person says which install the data beside this one is from."""
        if mine is not None:
            self._mine = mine
        threading.Thread(target=self._put_back, name="put back", daemon=True).start()
        return {"ok": True}

    def whose(self, mine: bool) -> dict:
        """The answer to `Whose`; the run goes on from the start."""
        self._mine = mine
        return self.run()

    @contextlib.contextmanager
    def _told(self) -> Iterator[None]:
        """What stops a run, said to the person as it is, with a retry."""
        try:
            yield
        except Whose as exc:
            self._emit(step="whose", message=str(exc))
        except Stopped as exc:
            self._emit(step="error", message=str(exc))
        except Exception as exc:  # noqa: BLE001
            self._emit(step="error", message=f"{type(exc).__name__}: {exc}")

    def _ready(self, d: Path) -> str:
        """Inside the lock: the install is closed, and whole again if something had left it half-way.
        -> what was put back, for the person."""
        if other_setups():
            raise Stopped(BUSY)
        problem = install_target_problem(d)
        if problem:
            raise Stopped(problem)
        try:
            only_real_folders(d)
        except OSError as exc:
            raise Stopped(f"{UNSEEN} ({exc})") from exc
        if self.mode == "update" and not is_install(d):
            raise Stopped(f"no holobuilder installed in {d}: nothing to update")
        if self.pid:
            self._emit(step="wait", state="run")
            wait_pid(self.pid)
        wait_closed(d, CLOSE_WAIT_S if self.pid else HAND_WAIT_S)
        if self.pid:
            self._emit(step="wait", state="done")
        self._emit(step="mend", state="run")
        notes = " ".join(recover(d, self._mine))
        self._token = self._key()  # it can have been in what was put back
        self._emit(step="mend", state="done", detail=notes)
        return notes

    def _put_back(self) -> None:
        with self._told(), only_one():
            d = Path(self.dir)
            notes = self._ready(d)
            said = notes or "Nothing was waiting to be put back."
            if is_install(d) and not whole(d):
                said += " holobuilder itself is not whole here, so it cannot be opened yet: install it again, and your data stays."
            self._emit(step="back", message=said, app=whole(d))

    def _download(self, package: dict, version: str, into: Path) -> None:
        """The package, byte for byte the signed one, or an error."""
        total, got, h = package["size"], 0, hashlib.sha256()
        t0, last = time.time(), 0.0
        with get(SERVER_URL, self._token, package["url"], 60) as r, open(into, "wb") as out:
            while got <= total and (chunk := r.read(1 << 18)):
                out.write(chunk)
                h.update(chunk)
                got += len(chunk)
                if time.time() - last > 0.1:
                    last = time.time()
                    rate = got / max(time.time() - t0, 1e-3)
                    self._emit(step="download", state="run", bytes=got, total=total, rate=rate)
        if got != total or h.hexdigest() != package["sha256"]:
            raise RuntimeError("the download arrived damaged (sha256 mismatch); try again")
        self._emit(step="download", state="done", bytes=got, total=total, version=version)

    def _unpack(self, zpath: Path, run: Path) -> None:
        """`run`/new: the whole package, and never a part of one."""
        with zipfile.ZipFile(zpath) as zf:
            files = zf.namelist()
            for i, n in enumerate(files):
                zf.extract(n, run / UNPACKED)
                if i % 40 == 0 or i == len(files) - 1:
                    self._emit(step="unpack", state="run", i=i + 1, n=len(files))
        if not has_app(run / UNPACKED) or not there(run / UNPACKED / "runtime"):
            raise RuntimeError("the package is not a holobuilder one")
        rename(run / UNPACKED, run / NEW)
        self._emit(step="unpack", state="done", n=len(files))

    def _run(self) -> None:
        with self._told(), only_one():
            self._install(Path(self.dir))

    def _install(self, d: Path) -> None:
        notes = self._ready(d)  # before anything is downloaded
        if not self._token:
            raise Stopped("Sign in first: the holobuilder server gives the app to the accounts it knows.")
        self._emit(step="pc", state="run")
        # asked again in every run: what a retry does is what the server says now
        meta = json.loads(fetch_bytes(SERVER_URL, self._token, "app/version.json", 30))
        import signing  # noqa: PLC0415

        signing.verify(signing.canonical(meta), meta.get("sig", ""))  # BadSignature: refuse
        outdated = setup_outdated(meta)
        if outdated:
            raise Stopped(outdated)
        package = package_of(meta)
        need = package["size"] * 4 / 1e9
        if free_gb(d) < need:
            raise Stopped(f"not enough free space: {free_gb(d):.1f} GB, {need:.1f} GB needed")
        self._emit(step="pc", state="done", detail=f"{free_gb(d):.0f} GB free")

        created = there(d) is None
        run = new_run(d)
        try:
            self._download(package, meta["latest"], run / "build.zip")
            self._unpack(run / "build.zip", run)

            # the installer the next update runs, or the one to open if this is cut short: this
            # release's own (setup_exe.py)
            write_marker(d, created)
            import setup_exe  # noqa: PLC0415

            setup_exe.remove_aside(d)
            kept = ""
            try:
                setup_exe.bring_current(
                    d,
                    meta,
                    lambda route: fetch_bytes(SERVER_URL, self._token, route),
                    running=Path(sys.executable) if FROZEN else None,
                )
            except Exception as exc:  # noqa: BLE001 -- this run goes on with its own code; the next one retries
                kept = f"the previous installer copy was kept ({exc})"

            # the new app in place, with this PC's data in it
            wait_closed(d, 5)  # the app may have been opened during the download
            had = has_app(d)
            if had:
                self._emit(step="keep", state="run")
                leave_folders(d)
            swap(d, run)
            if had:
                self._emit(step="keep", state="done", detail=notes)
        except Exception:
            with contextlib.suppress(OSError):
                if untouched(run):  # what could not be undone stays for `recover`
                    retire(run)
            raise
        self._emit(step="switch", state="run")
        # the server's key, so the app never asks for it
        api = d / "app" / "state" / "server_api.json"
        if not there(api):
            write_whole(api, json.dumps({"url": SERVER_URL, "token": self._token}, indent=1))
        self._emit(step="switch", state="done", **({"detail": kept} if kept else {}))

        self._emit(step="shortcuts", state="run")
        icon = d / "app" / "tools" / "app" / "ui" / "app.ico"
        for folder in shortcut_dirs():
            make_shortcut(
                folder / "holobuilder.lnk",
                d / "runtime" / "pythonw.exe",
                f'"{d / "app" / "tools" / "app" / "launcher.py"}"',
                d,
                icon,
            )
        register(d, meta["latest"])
        write_marker(d, created, done=True)
        self._emit(step="shortcuts", state="done")
        with contextlib.suppress(OSError):  # the old app and the download: the next run clears what is left
            retire(run)
        self._emit(step="done", version=meta["latest"], detail=notes)

    def launch(self) -> None:
        d = Path(self.dir)
        subprocess.Popen(
            [str(d / "runtime" / "pythonw.exe"), str(d / "app" / "tools" / "app" / "launcher.py")],
            cwd=str(d),
            env=clean_env(),
            creationflags=0x00000008 | 0x00000200,  # DETACHED | NEW_GROUP
        )
        self._window.destroy()

    def close(self) -> None:
        self._window.destroy()

    def uninstall(self) -> dict:
        threading.Thread(target=self._uninstall, name="uninstall", daemon=True).start()
        return {"ok": True}

    def _uninstall(self) -> None:
        with self._told(), only_one():
            self._remove(Path(self.dir))

    def _remove(self, d: Path) -> None:
        if not is_install(d):
            raise Stopped(f"{d} holds no holobuilder install: nothing was removed")
        if other_setups():
            raise Stopped(BUSY)
        if interrupted(d):
            raise Stopped(
                f"An update stopped half-way and your data is not all in the app. Open {d / SETUP_NAME} first: "
                "it puts it back. Nothing was removed."
            )
        self._emit(step="remove", state="run")
        # the app, its engine and workers all run d\runtime\python*.exe: close them first,
        # or Windows keeps their files and the folder cannot go
        runtime = str(d / "runtime").replace("'", "''")
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -like "
                f"'{runtime}\\*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}",
            ],
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        time.sleep(1.0)
        for folder in shortcut_dirs():
            (folder / "holobuilder.lnk").unlink(missing_ok=True)
        unregister()
        created = created_dir(d)
        # only what an install put here (INSTALLED); anything else in the folder stays. So do RESCUED
        # and the folder an older installer left beside it: they are what someone may still need
        for part in PARTS:
            shutil.rmtree(d / part, ignore_errors=True)
        (d / MARKER).unlink(missing_ok=True)
        import setup_exe  # noqa: PLC0415

        setup_exe.remove_aside(d)
        for run in runs(d):
            retire(run)
        clear(d)
        self._emit(step="remove", state="done")
        # this exe last, after it exits; then the folder, if the install made it and it is empty
        subprocess.Popen(
            removal_command(d / SETUP_NAME, d if created else None),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        rescued = [str(p) for p in (d / RESCUED, d.parent / LEGACY) if there(p)]
        self._emit(step="removed", left=rescued)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    system_trust.use_system_trust()  # before any HTTPS request (Google, our server)
    # our own agent: the server sits behind Cloudflare, whose browser checks stop Python's
    opener = urllib.request.build_opener()
    opener.addheaders = [("User-Agent", "holobuilder-setup")]
    urllib.request.install_opener(opener)
    mode = "uninstall" if "--uninstall" in args else "update" if "--update" in args else "install"
    pid = int(args[args.index("--pid") + 1]) if "--pid" in args else None
    folder = args[args.index("--dir") + 1] if "--dir" in args else None
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("holobuilder.setup")
    except (AttributeError, OSError):
        pass
    ensure_webview2()
    import webview  # noqa: PLC0415

    api = Api(mode, pid, folder)
    window = webview.create_window(
        "holobuilder setup" if mode != "uninstall" else "Remove holobuilder",
        url=str(UI),
        js_api=api,
        width=1280,
        height=780,
        min_size=(1100, 700),
        background_color="#0E0D20",
    )
    api._window = window
    webview.start(private_mode=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
