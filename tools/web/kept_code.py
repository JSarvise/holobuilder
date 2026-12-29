"""Where this server keeps the results it works out, and the code it keeps them under.

`kept` holds results by key under a code, and never answers one code with another's.
The key of a result says the request and the account's files (`materials_plan._kept_key`); the
code (`code_id`) says everything else that makes it: this version, every source of the solver,
of the web and of the refresh, the kernels' sources and the libraries compiled from them, the
interpreter and the numeric packages, and the switches of the environment that change how a
search runs. A result kept by other code than this is worked out again.

The folder (`folder`) is in this checkout's derived data (`paths.DUMPS`), beside the account's
dumps: it never leaves the PC and an update of the code leaves it to be emptied by the next
start. What it holds are plans (node and card ids, numbers) under digests; no credential and
no value of the environment is written. `LIMIT_BYTES` caps it (`kept.trim`: the results of
other codes go first, then the least recently used).
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import sys
import threading
from collections.abc import Mapping
from importlib import metadata
from pathlib import Path

import kept

from hbuilder import paths

# the folder's cap
LIMIT_BYTES = 300 * 2**20
# how often a running server brings the folder back under the cap
TRIM_EVERY_S = 600.0

# the code a result is made by, relative to the checkout
SOURCES = ("src/hbuilder", "tools/web", "tools/refresh", "tools/upgrades")
_SOURCE_SUFFIXES = (".py", ".c", ".h")
KERNEL_REL = "tools/web/kernel"
# the packages whose arithmetic a result comes out of
PACKAGES = ("numpy", "highspy")

# The environment's switches: every HB_* and HBUILDER_* variable is taken to change how a search
# runs, but the ones named here, which say where things are, who the user is or how the server
# talks. A new switch is in the code until it is named here: at worst its results are kept apart.
_NOT_A_SWITCH = re.compile(
    r"^(HB_KEPT(_.*)?|HB_(SESSION|SETUP|AUTH|API|ACCOUNT|TRACKER|GOOGLE|ADMIN|PUBLISH|CONTENT|MASTER)_.*"
    r"|HB_SERVER_URL|HB_CREDENTIAL_FILE|HB_GAME_KEYS|HB_APP_MODE|HB_ENGINE_LAUNCH|HB_BOARD_IMAGE"
    r"|HB_PARK_SCAN|HB_SCRIPTS|HB_KEEP_ME|HB_NO_GAME|HB_GOLDEN_AUDIT|HB_GOLDEN_OFFLINE"
    r"|HBUILDER_QUIET|HBUILDER_LOW_PRIORITY|HBUILDER_CUTOFFS_POLL_MIN)$"
)
# whatever its name starts with, a variable that holds a secret is never read
_SECRET = re.compile(r"TOKEN|SECRET|PASSWORD|CREDENTIAL|KEY|COOKIE")


def switches(environ: Mapping[str, str] | None = None) -> list[tuple[str, str]]:
    """The environment's variables that are part of the code, sorted."""
    environ = os.environ if environ is None else environ
    return sorted(
        (name, value)
        for name, value in environ.items()
        if name.startswith(("HB_", "HBUILDER_"))
        and not _NOT_A_SWITCH.match(name)
        and not _SECRET.search(name)
    )


def _sources(repo: Path) -> list[tuple[str, Path]]:
    found = []
    for rel in SOURCES:
        for folder, dirs, names in os.walk(repo / rel):
            dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", "tests", "static", "prebuilt"))
            for name in names:
                if name.endswith(_SOURCE_SUFFIXES) and not name.startswith("test_"):
                    path = Path(folder) / name
                    found.append((path.relative_to(repo).as_posix(), path))
    return sorted(found)


def _libraries(repo: Path) -> list[tuple[str, Path]]:
    """Every compiled library in the kernels' folder and in the one shipped with them: whichever
    a kernel loads is one of these."""
    folder = repo / KERNEL_REL
    found = [
        (path.relative_to(repo).as_posix(), path)
        for where in (folder, folder / "prebuilt")
        for path in (where.glob("*") if where.is_dir() else ())
        if path.suffix in (".dll", ".so") and path.is_file()
    ]
    return sorted(found)


def _version_of(package: str) -> str:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return "none"


def code_id(repo: Path | None = None, environ: Mapping[str, str] | None = None) -> str:
    """The code this process works results out with, as one digest (see the module's text)."""
    repo = paths.REPO if repo is None else repo
    h = hashlib.sha256()

    def say(*parts: str) -> None:
        for part in parts:
            h.update(part.encode("utf-8") + b"\0")
        h.update(b"\n")

    try:
        say("version", (repo / "src/hbuilder/VERSION").read_text("utf-8").strip())
    except OSError:
        say("version", "none")
    for rel, path in _sources(repo):
        # a clone may hold the same source with either line ending
        say("source", rel, hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest())
    for rel, path in _libraries(repo):
        say("library", rel, hashlib.sha256(path.read_bytes()).hexdigest())
    say("python", ".".join(map(str, sys.version_info[:3])), sys.implementation.name)
    say("platform", sys.platform, platform.machine())
    for package in PACKAGES:
        say("package", package, _version_of(package))
    for name, value in switches(environ):
        say("switch", name, value)
    return h.hexdigest()


def folder() -> Path:
    """Where this checkout's results are kept."""
    return paths.DUMPS / "kept"


def start() -> kept.Kept | None:
    """Name the store of this server and of the worker processes it starts, and keep its folder
    under the cap while the server runs. HB_KEPT=off keeps nothing; another value names the
    folder. Where the folder cannot be made, results are kept for this run alone, in a
    temporary folder that goes with the server."""
    named = os.environ.get(kept.ENV_FOLDER)
    if named == kept.OFF:
        return kept.start(None, "")
    code = os.environ.get(kept.ENV_CODE) or code_id()
    where = Path(named) if named else folder()
    if not kept.writable(where):
        from hbuilder.solver import parallel_refine  # noqa: PLC0415

        print(f"results are kept for this run only: {where} cannot be written", file=sys.stderr)
        try:
            return kept.start(kept.for_this_run(parallel_refine.pid_alive), code)
        except OSError:
            return kept.start(None, "")
    store = kept.start(where, code)
    if store is not None:
        print(f"board plans kept in {store.folder}", file=sys.stderr)
        threading.Thread(target=_keep_under_the_cap, args=(store,), name="kept-trim", daemon=True).start()
    return store


_STOP = threading.Event()


def _keep_under_the_cap(store: kept.Kept) -> None:
    while True:
        kept.trim(store.root, LIMIT_BYTES, keep=store.folder)
        if _STOP.wait(TRIM_EVERY_S):
            return
