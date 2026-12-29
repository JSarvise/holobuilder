"""Build the desktop app as one self-contained folder.

    python tools/app/build_app.py 0.1.0             # build/holobuilder/ + zip + its record, checked
    python tools/app/build_app.py --publish build/holobuilder-0.1.0.zip
    python tools/app/build_app.py --runtime-from holobuilder-0.0.9.zip    # its runtime/, no download
    python tools/app/build_app.py --runtime-from holobuilder-0.0.9.zip --renew    # and what PACKAGES moved

    build/holobuilder/
      runtime/   the official embeddable CPython PY_VERSION + the app's packages, pinned to
                 .venv's versions and installed by the full CPython of the same version
                 (python.org's NuGet package): the app runs a newer interpreter than .venv
                 (see PY_VERSION) with the same numbers
      app/       the code: src/, tools/web, tools/app, the refresh scripts (tools/refresh),
                 data/cards.json, the CHANGELOG, and the C kernels' libraries, compiled here from
                 the sources packaged beside them (cbuild.write_prebuilt; no -march=native: any x64)

The package is checked as it is built, and the build fails on any of: a kernel library missing, one
too many, not compiled from the sources beside it, or not answering as the Python it replaces
(kernel/selfcheck.py, run by the package's own interpreter); a module some packaged code imports, at
the top of a file or inside a function, that the package does not hold (`missing_imports`).

Those checks run on the zip, unpacked aside; a package that passes gets its record beside it
(`release_record`: its SHA-256, commit, kernels, installer and notes). --publish builds nothing: it
uploads exactly the zip it is given, the one that was tried on a real install (`update_install.py`),
and refuses when anything about it, this checkout or the installer is not what the record says.

Why not PyInstaller: the server and the refresh start their helpers as `[sys.executable, ...]`
(refresh_all, tracker_pull, the search's worker pool). Frozen, sys.executable is the app's exe
and every one of those calls would need rewriting; with a real python.exe they all work as they
are.

NOT in the build: dumps/ (the app syncs it from the server), state/ (this PC's settings and
account), data/owned.json and data/gacha (the account's own records: the app's refresh writes
both), research notes and captures.
"""

from __future__ import annotations

import argparse
import ast
import csv
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))  # this checkout's hbuilder first
from hbuilder import paths  # noqa: E402

HERE = paths.APP_DIR
REPO = paths.REPO
KERNEL = paths.WEB_DIR / "kernel"
for _folder in (HERE, KERNEL):
    if str(_folder) not in sys.path:
        sys.path.insert(0, str(_folder))
import cbuild  # noqa: E402
import release_record  # noqa: E402
import whats_new  # noqa: E402

BUILD = REPO / "build"
OUT = BUILD / "holobuilder"
CACHE = paths.DUMPS / "build_cache"
# The app's interpreter. 3.15's official Windows build is the tail-calling interpreter: the same
# doubles as 3.13 (golden identical with the same highspy), ~7 % faster In general and ~13 % on a
# song. The app does not ship UnityPy (the refresh's asset reader, whose native dependencies have
# no 3.15 wheels yet): a checkout on 3.15 reads the assets through .venv-assets (paths.assets_python)
PY_VERSION = "3.15.2"
PY_URL = f"https://www.python.org/ftp/python/{PY_VERSION}/python-{PY_VERSION}-embed-amd64.zip"
# the full CPython of the same version, which installs the runtime's packages (pip --target picks
# the wheels of the interpreter that runs it); python.org publishes each release there too
PY_FULL_URL = f"https://api.nuget.org/v3-flatcontainer/python/{PY_VERSION}/python.{PY_VERSION}.nupkg"

# Pinned to what .venv runs (pip freeze); pywebview brings pythonnet/bottle/...
PACKAGES = [
    "pycryptodome==3.23.0",
    "h2==4.3.0",
    "hpack==4.2.0",
    "hyperframe==6.1.0",
    "highspy==1.16.1",
    # highspy would pull it unpinned (requirements.txt)
    "numpy==2.5.4",
    "pillow==12.3.0",
    "pywebview==5.4",
    "truststore==0.10.5",
]

SITECUSTOMIZE = """try:
    import system_trust
    system_trust.use_system_trust()
except Exception:  # noqa: BLE001 -- never stop the interpreter from starting
    pass
"""

APP_PATHS = [
    "..\\app\\src",
    "..\\app\\tools\\web",
    "..\\app\\tools\\web\\kernel",
    "..\\app\\tools\\refresh",
    "..\\app\\tools\\app",
    "..\\app\\tools",
]

INCLUDE = [
    "src/",
    "tools/web/",
    "tools/app/",
    "tools/upgrades/",
    "data/cards.json",
    "data/cards_next.json",
    "config.json",
    "pyproject.toml",
    # the account snapshot's protobuf schema (account_snapshot.PROTO_DIR)
    "tools/recon/protobufs/",
]
# read at run time out of the research tree (found with an audit-hook trace): the
# the refresh scripts: the top level of tools/refresh only (no tests, no schema files)
REFRESH = "tools/refresh/"
EXCLUDE_PARTS = (
    "/test_",
    "/app/release/",  # the publisher's release scripts
    "/tests/",
    "/conftest.py",
    f"/kernel/{cbuild.PREBUILT}/",
    "__pycache__",
    "/.pytest_cache/",
    ".old-",
    ".bak",
)
# the publisher's own tools: they run on this PC or the VPS, never inside a user's app (the app
# imports none of them)
# gitignored on purpose (never in the public repo) but the app's refresh needs it: always shipped
PRIVATE_SHIPPED = ("tools/refresh/_game_keys.py",)
PUBLISHER_ONLY = {
    "tools/app/build_app.py",
    "tools/app/build_setup.py",
    "tools/app/publish.py",
    "tools/app/release_channel.py",
    "tools/app/release_record.py",
    "tools/app/update_install.py",
    "tools/app/rehearse_update.py",
    "tools/app/users.py",
    "tools/refresh/event_tracker.py",
    "tools/refresh/probe_work_power.py",  # a measurement against the server, never run by the app
}


def app_files() -> list[str]:
    # tracked AND new-but-not-ignored: a build must not silently drop a file that is simply not
    # committed yet (e.g. a new app.css/tour.js)
    tracked = (
        subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=REPO,
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .split("\0")
    )
    out = []
    for rel in filter(None, tracked):
        # top-level scripts of the refresh folder
        top_refresh = rel.startswith(REFRESH) and "/" not in rel[len(REFRESH) :] and rel.endswith(".py")
        if not (
            top_refresh
            or any(rel == p or rel.startswith(p) for p in INCLUDE if p.endswith("/"))
            or rel in INCLUDE
        ):
            continue
        if (
            any(x in "/" + rel for x in EXCLUDE_PARTS)
            or rel.split("/")[-1].startswith("test_")
            or rel in PUBLISHER_ONLY
        ):
            continue
        out.append(rel)
    out += [rel for rel in PRIVATE_SHIPPED if (REPO / rel).is_file()]
    return sorted(set(out))


def fetch_python() -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    z = CACHE / PY_URL.rsplit("/", 1)[1]
    if not z.is_file():
        print(f"downloading {PY_URL}")
        with urllib.request.urlopen(PY_URL, timeout=120) as r:  # noqa: S310 -- python.org
            z.write_bytes(r.read())
    return z


def full_python() -> Path:
    """`python.exe` of the full CPython PY_VERSION (unpacked once into the build cache), with pip."""
    home = CACHE / f"python-{PY_VERSION}-full"
    exe = home / "tools" / "python.exe"
    if not exe.is_file():
        CACHE.mkdir(parents=True, exist_ok=True)
        pkg = CACHE / PY_FULL_URL.rsplit("/", 1)[1]
        if not pkg.is_file():
            print(f"downloading {PY_FULL_URL}")
            with urllib.request.urlopen(PY_FULL_URL, timeout=120) as r:  # noqa: S310 -- python.org's package
                pkg.write_bytes(r.read())
        with zipfile.ZipFile(pkg) as zf:
            zf.extractall(home)
        subprocess.run([str(exe), "-m", "ensurepip"], check=True)
    out = subprocess.run(
        [str(exe), "-c", "import platform; print(platform.python_version())"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if out != PY_VERSION:
        raise SystemExit(f"{exe} runs Python {out}, not {PY_VERSION}")
    return exe


def install_into(site: Path, what: list[str]) -> None:
    """`pip install --target site` with the full CPython of the runtime's version: it IS the target
    platform (win_amd64), so pip picks the runtime's wheels."""
    subprocess.run(
        [
            str(full_python()),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-warn-script-location",
            "--target",
            str(site),
            *what,
        ],
        check=True,
    )


def write_import_paths(dest: Path) -> None:
    """The runtime's ._pth, with the import paths of this build (`APP_PATHS`)."""
    pth = next(dest.glob("python*._pth"))
    # The ._pth keeps the runtime ISOLATED: without it CPython also finds the PC's own Python
    # through the registry and mixes its Lib in. The
    # price: a ._pth means no script directory on sys.path and no PYTHONPATH, and the project's
    # scripts import their neighbours -- so every script directory is listed here instead
    # (checked: no module name appears in two of them).
    pth.write_text(
        "\n".join(
            [next(dest.glob("python*.zip")).name, ".", "Lib\\site-packages", *APP_PATHS, "import site", ""]
        ),
        "utf8",
    )


def build_runtime(dest: Path) -> None:
    with zipfile.ZipFile(fetch_python()) as zf:
        zf.extractall(dest)
    write_import_paths(dest)
    site = dest / "Lib" / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    # proxy_tools (a pywebview dependency) ships as an sdist only: no --only-binary
    install_into(site, PACKAGES)
    # every process of the runtime verifies HTTPS through Windows (system_trust.py)
    (site / "sitecustomize.py").write_text(SITECUSTOMIZE, "utf8")


def installed(site: Path) -> dict[str, tuple[str, Path]]:
    """`{package: (version, its dist-info folder)}` of a site-packages folder."""
    found = {}
    for info in site.glob("*.dist-info"):
        name, _, version = info.name.removesuffix(".dist-info").rpartition("-")
        found[name.lower().replace("_", "-")] = (version, info)
    return found


def renew_packages(site: Path) -> list[str]:
    """Bring to the build's version the packages of `site` that PACKAGES pins at another one, and
    nothing else: what each installed (its RECORD) goes away and the pinned wheel takes its place,
    without its dependencies. pip downloads it. -> the packages renewed."""
    have = installed(site)
    stale = [p for p in PACKAGES if have.get(p.split("==")[0], ("",))[0] != p.split("==")[1]]
    if not stale:
        return []
    root = site.resolve()
    for p in stale:
        if p.split("==")[0] not in have:
            continue
        info = have[p.split("==")[0]][1]
        with (info / "RECORD").open(encoding="utf8", newline="") as f:
            files = [(root / row[0]).resolve() for row in csv.reader(f) if row]
        folders = set()
        for path in files:
            if path.is_relative_to(root):
                path.unlink(missing_ok=True)
                folders |= {d for d in path.parents if d != root and d.is_relative_to(root)}
        for folder in sorted(folders, key=lambda d: len(d.parts), reverse=True):
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        shutil.rmtree(info, ignore_errors=True)  # what pip wrote there and RECORD does not list
    print("renewed in the runtime: " + ", ".join(stale))
    install_into(site, ["--no-deps", *stale])
    return stale


def runtime_from(package: Path, dest: Path, renew: bool = False) -> None:
    """The runtime/ of a package already built, when it is the one this build would make: the same
    interpreter, the same packages at the same versions and the same import paths. For a build
    without network; anything that differs is named and stops it. `renew`: the packages PACKAGES
    pins at another version are downloaded first (`renew_packages`) and the import paths are written
    as this build has them, so a release that moves a package or adds a folder of code ships the
    rest of the runtime as it was."""
    with zipfile.ZipFile(package) as zf:
        for name in zf.namelist():
            if name.startswith("runtime/"):
                zf.extract(name, dest.parent)
    if renew:
        renew_packages(dest / "Lib" / "site-packages")
        write_import_paths(dest)
    have = {name: version for name, (version, _info) in installed(dest / "Lib" / "site-packages").items()}
    wrong = [
        f"{p}: {have.get(p.split('==')[0])}"
        for p in PACKAGES
        if have.get(p.split("==")[0]) != p.split("==")[1]
    ]
    exe = subprocess.run(
        [str(dest / "python.exe"), "-c", "import platform; print(platform.python_version())"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if exe != PY_VERSION:
        wrong.append(f"Python {exe}, not {PY_VERSION}")
    listed = next(dest.glob("python*._pth")).read_text("utf8").split("\n")
    wrong += [f"import path {p} is missing" for p in APP_PATHS if p not in listed]
    start = dest / "Lib" / "site-packages" / "sitecustomize.py"
    if not start.is_file() or start.read_text("utf8") != SITECUSTOMIZE:
        wrong.append("sitecustomize.py is another one")
    if wrong:
        raise SystemExit(f"{package.name}'s runtime is not this build's: " + "; ".join(wrong))


VERSION_SOURCE = REPO / "src" / "hbuilder" / "VERSION"


def source_version() -> str:
    """The version the checkout declares (`src/hbuilder/VERSION`, which pyproject.toml reads too)."""
    return VERSION_SOURCE.read_text("utf8").strip()


def package_kernels(app: Path) -> None:
    """The kernels' libraries, compiled from the sources in the package itself (never the ones this
    checkout happens to hold), and exactly those."""
    folder = app / KERNEL.relative_to(REPO)
    cbuild.write_prebuilt(folder / cbuild.PREBUILT, folder)
    stray = [p.name for p in folder.glob("*.dll")] + [p.name for p in folder.glob("*.so")]
    problems = cbuild.prebuilt_problems(folder) + [f"{name} is not a packaged library" for name in stray]
    if problems:
        raise SystemExit("the package's kernels are wrong: " + "; ".join(problems))


# Modules a file of the package may ask for without having: {module: the files that may}. An import
# of one anywhere else stops the build.
OPTIONAL_IMPORTS = {
    # the game's asset bundles: only the publisher's refresh reads them, the app gets what they
    # give from the server (PY_VERSION, above), and `requests` is what downloads them
    "UnityPy": None,  # any file
    "requests": ("tools/refresh/octo_fetch.py",),
    "cricodecs": None,  # song audio, research
    "_baked": ("tools/app/installer.py",),  # made by build_setup.py inside the installer's exe
    "_game_keys": ("tools/refresh/game_keys.py",),  # PRIVATE_SHIPPED: `not_released` requires it
    # replaying an exported team needs a source checkout (tests/golden), and says so
    "freeze": ("tools/refresh/team_file.py",),
    "sandbox": ("tools/refresh/team_file.py",),
    # the cross-process lock takes `msvcrt` on Windows and `fcntl` elsewhere (a source checkout on
    # Linux); the package's Windows interpreter has only the first
    "fcntl": ("tools/refresh/holowork_log.py",),
}


def packaged_imports(app: Path) -> dict[str, list[str]]:
    """{top-level module: files that import it} for every absolute import in the packaged code, the
    ones inside functions included: those fail only when that code runs, on the user's PC."""
    found: dict[str, list[str]] = {}
    for path in sorted(app.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(app).as_posix()
        for node in ast.walk(ast.parse(path.read_bytes())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            for name in {n.split(".")[0] for n in names}:
                found.setdefault(name, []).append(rel)
    return found


def missing_imports(package: Path) -> dict[str, list[str]]:
    """The modules packaged code imports that the package's own interpreter does not find."""
    wanted = packaged_imports(package / "app")
    probe = (
        "import importlib.util, json, sys; names = json.load(sys.stdin); "
        "print(json.dumps([n for n in names if n not in sys.builtin_module_names "
        "and importlib.util.find_spec(n) is None]))"
    )
    run = subprocess.run(
        [str(package / "runtime" / "python.exe"), "-c", probe],
        input=json.dumps(sorted(wanted)),
        capture_output=True,
        text=True,
        check=True,
        cwd=str(package),
    )
    missing = {}
    for name in json.loads(run.stdout):
        allowed = OPTIONAL_IMPORTS.get(name, ())
        files = [] if allowed is None else [f for f in wanted[name] if f not in allowed]
        if files:
            missing[name] = files
    return missing


def check_package(package: Path) -> None:
    """The package as a user's PC runs it, before anything is served: its own interpreter, no
    compiler on the PATH, every kernel called and every import found."""
    missing = missing_imports(package)
    if missing:
        raise SystemExit(
            "the package lacks modules its code imports: "
            + "; ".join(f"{name} ({', '.join(files[:3])})" for name, files in missing.items())
        )
    windows = os.environ.get("SystemRoot", r"C:\Windows")
    run = subprocess.run(
        [str(package / "runtime" / "python.exe"), "-B", str(package / "app/tools/web/kernel/selfcheck.py")],
        capture_output=True,
        text=True,
        cwd=str(package),
        env={**os.environ, "PATH": rf"{windows}\System32", "PYTHONUTF8": "1"},
    )
    if run.returncode:
        raise SystemExit(f"the package's kernels do not work:\n{run.stdout}{run.stderr}")
    print(f"package checked: {len(cbuild.SHIPPED)} kernels called, every import found")


def package_path(version: str) -> Path:
    return BUILD / f"holobuilder-{version}.zip"


def check_zip(package: Path) -> None:
    """Unpack `package` aside and put it through every check: its own interpreter, kernels and
    imports (`check_package`), then its server (`smoke`). The zip itself, not the folder it was
    made from: it is the file people get."""
    folder = BUILD / "checked"
    shutil.rmtree(folder, ignore_errors=True)
    with zipfile.ZipFile(package) as zf:
        zf.extractall(folder)
    check_package(folder)
    smoke(folder)
    shutil.rmtree(folder, ignore_errors=True)


def record(zpath: Path, version: str, begun: tuple[str, list[str]]) -> None:
    """Write the package's record and say whether it can be published. `begun`: the commit and
    `not_released()` when the build started copying."""
    commit, problems = begun
    if (head(), not_released()) != begun:
        problems = [*problems, "this checkout changed while it was being built"]
    notes = setup = None
    try:
        notes = changelog(version, zpath)
    except SystemExit as exc:
        problems = [*problems, str(exc)]
    try:
        setup = release_record.sha256(setup_exe_for_release())
    except SystemExit as exc:
        problems = [*problems, str(exc)]
    release_record.write(zpath, commit=commit, setup_sha256=setup, notes=notes or "", problems=problems)
    print(f"record {release_record.path_for(zpath)}")
    if problems:
        print("This package cannot be published:", *problems, sep="\n  ")
    else:
        print(f"Next, try it on this PC's install: python tools/app/update_install.py {zpath}")


def build(version: str, runtime: Path | None = None, renew: bool = False) -> Path:
    zpath = package_path(version)
    release_record.path_for(zpath).unlink(missing_ok=True)  # the old one is not this build's
    begun = head(), not_released()
    if OUT.exists():
        shutil.rmtree(OUT)
    t0 = time.time()
    if runtime is None:
        build_runtime(OUT / "runtime")
    else:
        runtime_from(runtime, OUT / "runtime", renew)
    files = app_files()
    for rel in files:
        dst = OUT / "app" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, dst)
    (OUT / "app" / "tools" / "app" / "VERSION").write_text(version, "utf8")
    # the notes this package was built with (whats_new.py): the same file GitHub shows
    shutil.copy2(changelog_file(), OUT / "app" / whats_new.CHANGELOG_NAME)
    package_kernels(OUT / "app")
    # every holomem's face, small, so a first start shows them before any sync (Settings, the
    # app's icon): 128 px webp from the synced member_icons
    from PIL import Image  # noqa: PLC0415

    faces = OUT / "app" / "tools" / "app" / "ui" / "faces"
    faces.mkdir(parents=True, exist_ok=True)
    for png in sorted((paths.DUMPS / "member_icons").glob("chr-*.png")):
        with Image.open(png) as im:
            im = im.convert("RGBA")
            im.thumbnail((128, 128))
            im.save(faces / f"{png.stem}.webp", quality=88, method=6)
    # the shortcut's icon until the app writes the chosen holomem's (Nene by default)
    import launcher  # noqa: PLC0415

    ico = launcher.icon_file("chr-00031")
    if ico:
        shutil.copy2(ico, OUT / "app" / "tools" / "app" / "ui" / "app.ico")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(OUT.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                zf.write(p, p.relative_to(OUT).as_posix())
    size = sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file())
    print(f"built {OUT} ({len(files)} app files, {size / 1e6:.0f} MB) in {time.time() - t0:.0f} s")
    print(f"zip   {zpath} ({zpath.stat().st_size / 1e6:.0f} MB)")
    check_zip(zpath)
    record(zpath, version, begun)
    return zpath


def changelog_file() -> Path:
    path = whats_new.changelog_path(REPO)
    if path is None:
        raise SystemExit(f"no {whats_new.CHANGELOG_NAME} in {REPO}")
    return path


def changelog(version: str, package: Path) -> str:
    """The update banner's line for `version`: the headline of its entry in the CHANGELOG inside
    `package`. A package without that entry on top is not published."""
    found = whats_new.parse(release_record.inside(package, release_record.CHANGELOG))
    if not found or found[0]["version"] != version or not whats_new.headline(found[0]):
        raise SystemExit(
            f"the package's CHANGELOG has no entry for {version} on top: write it (## {version} "
            f"({time.strftime('%Y-%m-%d')}), then its points) in {changelog_file()} and build again"
        )
    return whats_new.headline(found[0])


def setup_exe_for_release() -> Path:
    """The installer this release names (build_setup.py's exe): every install and update puts
    it next to app/, so the next update runs this release's installer.py. Refused when it was
    built from other sources than this checkout's."""
    sys.path.insert(0, str(HERE))
    import build_setup  # noqa: PLC0415

    exe, stamp = build_setup.EXE, build_setup.STAMP
    built_from = stamp.read_text("utf8").strip() if stamp.is_file() else ""
    if not exe.is_file() or built_from != build_setup.sources_digest():
        raise SystemExit(
            f"{exe} is missing or was built from other sources than this checkout's "
            "(installer.py, setup_exe.py, signing.py, system_trust.py, ui/): run "
            "tools/app/build_setup.py first, then publish"
        )
    return exe


def head() -> str:
    """This checkout's commit."""
    run = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, check=True)
    return run.stdout.strip()


def publishable(zpath: Path, version: str) -> dict:
    """`zpath`'s record, when that file is what this checkout releases: the bytes that were built and
    tried, from this very commit with its code untouched, with these kernels and this installer.
    Anything else stops here, before a test runs or a byte leaves this PC."""
    rec = release_record.read(zpath)  # refuses a zip that is not the recorded one
    wrong = list(rec["problems"])
    if rec["version"] != version:
        wrong.append(f"it is {rec['version']} and this checkout declares {version}")
    if rec["commit"] != head():
        wrong.append(f"it was built from commit {rec['commit'][:10]} and this checkout is at {head()[:10]}")
    wrong += not_released()
    if not rec.get("installed_at"):
        wrong.append("it has not been tried on a real install: tools/app/update_install.py, then publish it")
    packaged = release_record.kernels(zpath)
    if packaged != rec["kernels"]:
        wrong.append("its kernels are not the recorded ones")
    ours = {name: cbuild.source_digest(KERNEL / f"{name}.c") for name in cbuild.LIBRARIES}
    if {name: entry["sources"] for name, entry in packaged.items()} != ours:
        wrong.append("its kernels were not compiled from this checkout's sources")
    try:
        if release_record.sha256(setup_exe_for_release()) != rec["setup_sha256"]:
            wrong.append("the installer in build/ is not the one it was built with")
    except SystemExit as exc:  # none built from these sources
        wrong.append(str(exc))
    try:
        if changelog(rec["version"], zpath) != rec["notes"]:
            wrong.append("its notes are not the recorded ones")
    except SystemExit as exc:  # no entry for its version
        wrong.append(str(exc))
    if wrong:
        raise SystemExit(f"{zpath.name} is not published:\n  " + "\n  ".join(dict.fromkeys(wrong)))
    return rec


def live_channel():
    """The published version.json, through the publisher's ssh (release_channel.Channel)."""
    import publish as pub  # noqa: PLC0415
    import release_channel  # noqa: PLC0415

    return release_channel.Channel(pub.ssh, pub.ssh_target())


def publish(zpath: Path, rec: dict, min_version: str, channel, was: bytes) -> None:
    """Upload the recorded zip and its installer, then name them in a signed version.json, in place of
    `was`, the live one it was decided on (kept first; b"" when there is none)."""
    import release_channel  # noqa: PLC0415

    setup = setup_exe_for_release()
    if release_record.sha256(zpath) != rec["sha256"] or release_record.sha256(setup) != rec["setup_sha256"]:
        raise SystemExit("the package or the installer changed while it was being checked: nothing published")
    route = channel.put(zpath, zpath.name, rec["sha256"])
    new = release_channel.version_file(
        latest=rec["version"],
        min_version=min_version,
        notes=rec["notes"],
        package={"url": route, "sha256": rec["sha256"], "size": rec["size"]},
        setup=channel.put_setup(setup, rec["setup_sha256"]),
    )
    if was:
        print(f"kept  {channel.save(was)}")
    channel.replace(was, new)
    print(f"published {rec['version']}: {route} (sha256 {rec['sha256'][:12]}...)")


# A broken release reaches every user who updates: once the package is the recorded one
# (`publishable`), --publish runs these tests (the app, the pages' JS, the per-song scorer; ~40 s)
# and puts that same zip through its checks again (`check_zip`: every kernel called, its own server
# started, its pages asked for). Any of them failing stops it; nothing reaches the server.
GATE_TESTS = (
    "tools/app",
    "tools/web/kernel/test_cbuild.py",
    "tools/web/test_about.py",
    "tools/web/test_js_syntax.py",
    "tests/test_song_rank.py",
    "tests/test_score_song.py",
    "tests/test_gates.py",
)
SMOKE_PAGES = ("/optimizer", "/upgrades", "/event", "/hb-shell.js")


def not_released() -> list[str]:
    """What would go into the package and is not in the commit being released (the data a refresh
    writes aside: data/ is brought up to date between releases), and what the package needs that
    this PC does not have."""
    changed = subprocess.run(
        ["git", "status", "--porcelain", "-z", "--untracked-files=all"],
        cwd=REPO,
        capture_output=True,
        check=True,
    ).stdout.decode()
    ours = set(app_files()) - set(PRIVATE_SHIPPED)
    ours.add(changelog_file().relative_to(REPO).as_posix())
    found = [
        f"{item[3:]} is not as committed"
        for item in changed.split("\0")
        if item[3:] in ours and not item[3:].startswith("data/")
    ]
    return found + [f"{rel} is missing" for rel in PRIVATE_SHIPPED if not (REPO / rel).is_file()]


def gate_tests() -> None:
    t0 = time.time()
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *GATE_TESTS],
        cwd=str(REPO),
        capture_output=True,
        text=True,
    )
    tail = (run.stdout or "").strip().splitlines()[-1:] or ["(no output)"]
    if run.returncode != 0:
        print(run.stdout[-3000:], run.stderr[-2000:], sep="\n")
        raise SystemExit(f"gate tests FAILED ({tail[0]}): nothing published")
    print(f"tests {tail[0]} ({time.time() - t0:.0f} s)")


def smoke(package: Path, timeout_s: float = 90.0) -> None:
    """Start the server of an unpacked package with its own runtime, as the launcher does, and require
    every SMOKE_PAGES page to answer 200 and the server to have every kernel a search needs."""
    import launcher  # noqa: PLC0415

    port = launcher.app_port(8799)  # another server on it would answer for the built one
    py = package / "runtime" / "python.exe"
    log = BUILD / "smoke.log"
    with open(log, "wb") as out:
        proc = subprocess.Popen(
            [str(py), "-u", str(package / "app" / "tools" / "web" / "server.py"), "--port", str(port)],
            cwd=str(package / "app"),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            deadline, base = time.time() + timeout_s, f"http://127.0.0.1:{port}"
            while True:
                if proc.poll() is not None:
                    raise SystemExit(
                        f"smoke: the built app's server stopped at start (see {log}): nothing published"
                    )
                try:
                    with urllib.request.urlopen(base + SMOKE_PAGES[0], timeout=2):
                        break
                except OSError:
                    if time.time() > deadline:
                        raise SystemExit(
                            f"smoke: no answer in {timeout_s:.0f} s (see {log}): nothing published"
                        ) from None
                    time.sleep(0.5)
            for page in SMOKE_PAGES:
                with urllib.request.urlopen(base + page, timeout=10) as r:
                    if r.status != 200:
                        raise SystemExit(f"smoke: {page} answered {r.status}: nothing published")
            with urllib.request.urlopen(base + "/api/app", timeout=10) as r:
                doc = json.loads(r.read())
            if doc["problem"] or set(doc["kernels"]) != set(cbuild.SHIPPED):
                raise SystemExit(f"smoke: the built app cannot search ({doc}): nothing published")
            print(f"smoke: the built app served {', '.join(SMOKE_PAGES)} with every kernel loaded")
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "version",
        nargs="?",
        default=None,
        help="X.Y.Z; default and only accepted value: src/hbuilder/VERSION, the version's one source",
    )
    ap.add_argument(
        "--publish",
        type=Path,
        default=None,
        metavar="ZIP",
        help="upload this package, built and tried before, and make it the latest (builds nothing)",
    )
    ap.add_argument(
        "--min-version",
        default=None,
        help="--publish: the oldest version that may go on without updating. Left out, the one published "
        "now stays; it can only be lowered here (release_channel.py require is what raises it)",
    )
    ap.add_argument(
        "--runtime-from",
        type=Path,
        default=None,
        metavar="ZIP",
        help="take runtime/ from this built package instead of downloading it (same Python, same packages)",
    )
    ap.add_argument(
        "--renew",
        action="store_true",
        help="--runtime-from: download the packages this build pins at another version, write its import "
        "paths and keep the rest",
    )
    args = ap.parse_args(argv)
    declared = source_version()
    if args.version is None:
        args.version = declared
    elif args.version != declared:
        ap.error(f"src/hbuilder/VERSION says {declared}: change it there first, then build")
    if args.renew and args.runtime_from is None:
        ap.error("--renew goes with --runtime-from")
    if args.publish is not None:
        if args.runtime_from is not None:
            ap.error("--publish builds nothing: --runtime-from is for a build")
        import release_channel  # noqa: PLC0415

        rec = publishable(args.publish, args.version)
        channel = live_channel()
        was = channel.if_any()
        oldest = release_channel.optional_min(was, args.version, args.min_version)
        print(f"{args.version} comes out optional: only apps older than {oldest} must update, as now")
        gate_tests()
        check_zip(args.publish)
        publish(args.publish, rec, oldest, channel, was)
        return 0
    package = package_path(args.version)
    tried = release_record.tried(package)
    if tried:
        raise SystemExit(
            f"{package} was installed on this PC ({tried}) and can be published as it is. Building "
            "would replace it: move it and its .json away first"
        )
    build(args.version, args.runtime_from, args.renew)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
