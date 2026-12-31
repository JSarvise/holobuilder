"""The search's C kernels: which there are, how they are compiled, and which library a process loads.

The flags are part of the contract, not a preference: `-ffp-contract=off` (no fused
multiply-add, which would round differently) and no `-ffast-math`, so every kernel is
bit-identical to the Python it replaces, on either platform.

The library is `<name>.dll` on Windows and `lib<name>.so` elsewhere: a `<name>.so` next to
`<name>.py` would be taken by Python's import system as an extension module of the same name.

A PC without a compiler runs the libraries that came with the sources: the desktop app and the
public repository carry `prebuilt/` (Windows x64) with a manifest that names, for each library,
the exact sources it was compiled from (`source_digest`). `build` uses one only when those are
the sources on disk and the file is the one the manifest describes, so a library never stands
for other sources than its own; anything else is compiled, or is an error.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from collections.abc import Iterable
from pathlib import Path

HERE = Path(__file__).resolve().parent

# The kernels' loaders (`<name>.py` here), the one list of them: setup builds these, the server
# requires them, the app's package and the public export carry them.
KERNELS = ("notewalk", "connect", "surrogate", "cdvar", "jointmatch", "lawmerge", "planfast")
# The ones a server also starts without: `teamscreen` proposes the teams of a Holomem Rating and
# of a song's Score by the Max, and the search that ran before it answers in its place, slower;
# `teambuy` buys the boards of a Holomem Rating's teams, and the joint planner buys them without it. They are
# built, shipped and checked with the others, so a package that lacks one is refused; only a PC that lost it goes on.
OPTIONAL = ("teamscreen", "teambuy")
SHIPPED = (*KERNELS, *OPTIONAL)
# a loader whose C code is compiled into another kernel's library
SHARES = {"jointmatch": "connect"}
# the libraries those loaders open
LIBRARIES = tuple(name for name in SHIPPED if name not in SHARES)

CFLAGS = ["-O2", "-ffp-contract=off", "-fno-fast-math", "-shared", "-fPIC"]
# for the libraries that travel: the same sources and compiler give the same file
REPRODUCIBLE = ["-Wl,--no-insert-timestamp"]

PREBUILT = "prebuilt"  # the folder, beside the sources
MANIFEST = "kernels.json"
PREBUILT_PLATFORM = "win-amd64"  # the only platform prebuilt libraries are made for

_INCLUDE = re.compile(rb'^[ \t]*#[ \t]*include[ \t]+"([^"]+)"', re.M)


class KernelUnavailable(RuntimeError):
    """No library for a kernel: none was shipped for these sources and none can be compiled."""


def library(folder: Path, name: str, platform: str = sys.platform) -> Path:
    """Where kernel `name`'s compiled library lives."""
    return folder / (f"{name}.dll" if platform == "win32" else f"lib{name}.so")


def sources(source: Path) -> list[Path]:
    """`source` and every file it includes with quotes, through the files those include."""
    found: dict[Path, None] = {}
    todo = [source]
    while todo:
        path = todo.pop()
        if path in found:
            continue
        found[path] = None
        todo += [path.parent / name.decode() for name in _INCLUDE.findall(path.read_bytes())]
    return sorted(found)


def source_digest(source: Path) -> str:
    """One hash of what `source`'s library is made from: its files (`sources`) and the flags.
    Line endings do not count: a Windows clone may have them as CRLF."""
    h = hashlib.sha256("\0".join(CFLAGS).encode())
    for path in sources(source):
        h.update(b"\0" + path.name.encode() + b"\0" + path.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def prebuilt(source: Path, platform: str | None = None) -> Path | None:
    """The shipped library of `source`, when there is one for this platform, made from exactly
    the sources on disk, and intact."""
    folder = source.parent / PREBUILT
    try:
        doc = json.loads((folder / MANIFEST).read_text("utf-8"))
        entry = doc["libraries"][source.stem]
        if doc["platform"] != (platform or sysconfig.get_platform()):
            return None
        path = folder / entry["file"]
        if (
            hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"]
            and source_digest(source) == entry["sources"]
        ):
            return path
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


# Where a library compiled here is told from a stale one by what it was made from, not by dates: a
# ZIP from GitHub gives every file its commit's date, older than a library compiled before it was
# unpacked over. On Windows the shipped libraries already answer that, and the dates stay for a
# checkout that has none.
BY_CONTENT = sys.platform != "win32"


def _made_from(target: Path) -> Path:
    """Beside a library compiled here: the digest of its sources."""
    return target.with_name(target.name + ".sources")


def _fresh(source: Path, target: Path) -> bool:
    """`target` exists and was made from the sources there are now."""
    if not target.exists():
        return False
    if BY_CONTENT:
        try:
            return _made_from(target).read_text("ascii").strip() == source_digest(source)
        except (OSError, ValueError):
            return False
    built = target.stat().st_mtime_ns
    return all(path.stat().st_mtime_ns <= built for path in sources(source))


def build(source: Path, target: Path, what: str, force: bool = False) -> Path:
    """The library of `source` to load: the shipped one (`prebuilt`), else `target`, compiled when
    it is missing or was made from other sources (`_fresh`). `force` always compiles. Raises
    `KernelUnavailable` when there is nothing to load and no compiler.

    The compiler writes a private file that then replaces `target` in one step, so processes
    building at once (the server and its spawned workers) never load a half-written library.
    When the replace is refused because another process already holds a fresh `target` open
    (Windows), that one is used."""
    if not force:
        shipped = prebuilt(source)
        if shipped is not None:
            return shipped
        if _fresh(source, target):
            return target
    gcc = shutil.which("gcc")
    if gcc is None:
        raise KernelUnavailable(
            f"no gcc on PATH; the {what} kernel cannot be built"
            + (" again, and its library is not of these sources" if target.exists() else "")
        )
    tmp = target.with_name(f"{target.stem}.{os.getpid()}.tmp{target.suffix}")
    digest = source_digest(source)
    try:
        subprocess.run([gcc, *CFLAGS, "-o", str(tmp), str(source)], check=True)
        try:
            os.replace(tmp, target)
        except PermissionError:
            if not _fresh(source, target):
                raise
    finally:
        tmp.unlink(missing_ok=True)
    if BY_CONTENT:
        _made_from(target).write_text(digest + "\n", "ascii")
    return target


def write_prebuilt(folder: Path, kernel_dir: Path = HERE) -> Path:
    """Compile every library of `kernel_dir` into `folder` with the manifest `prebuilt` reads.
    `folder` holds exactly that afterwards. Windows x64 with gcc only."""
    if sysconfig.get_platform() != PREBUILT_PLATFORM:
        raise KernelUnavailable(f"prebuilt libraries are made on {PREBUILT_PLATFORM}")
    gcc = shutil.which("gcc")
    if gcc is None:
        raise KernelUnavailable("no gcc on PATH: the kernels cannot be compiled")
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    entries = {}
    with tempfile.TemporaryDirectory(prefix="hb_kernels_") as tmp:
        for name in LIBRARIES:
            source = kernel_dir.resolve() / f"{name}.c"
            # under its own name and no path: the linker writes the one inside the library and
            # chooses its base address from the other
            made = library(Path(tmp), name, "win32")
            subprocess.run([gcc, *CFLAGS, *REPRODUCIBLE, "-o", made.name, str(source)], check=True, cwd=tmp)
            data = made.read_bytes()
            (folder / made.name).write_bytes(data)
            entries[name] = {
                "file": made.name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "sources": source_digest(source),
                "from": [path.name for path in sources(source)],
            }
    version = subprocess.run([gcc, "-dumpfullversion"], capture_output=True, text=True, check=True).stdout
    doc = {
        "platform": PREBUILT_PLATFORM,
        "compiler": f"gcc {version.strip()}",
        "flags": CFLAGS,
        "libraries": entries,
    }
    (folder / MANIFEST).write_bytes((json.dumps(doc, indent=1) + "\n").encode())
    return folder


def prebuilt_problems(kernel_dir: Path) -> list[str]:
    """What is wrong with the shipped libraries of `kernel_dir`: one missing, one too many, one
    that is not the manifest's or not its sources'. [] when the set is exactly `LIBRARIES`."""
    folder = kernel_dir / PREBUILT
    have = {p.name for p in folder.iterdir()} if folder.is_dir() else set()
    want = {library(folder, name, "win32").name for name in LIBRARIES} | {MANIFEST}
    found = [f"{PREBUILT}/{name} is missing" for name in sorted(want - have)]
    found += [f"{PREBUILT}/{name} belongs to no kernel" for name in sorted(have - want)]
    if not found:
        found += [
            f"{PREBUILT}/{name}.dll was not compiled from the sources beside it"
            for name in LIBRARIES
            if prebuilt(kernel_dir / f"{name}.c", PREBUILT_PLATFORM) is None
        ]
    return found


def load_all(names: Iterable[str] = KERNELS) -> dict[str, str]:
    """Load every kernel as the search does -> {kernel: what went wrong}, {} when all are there.
    `names`: those a search cannot start without, unless others are asked for (`OPTIONAL`)."""
    import importlib  # noqa: PLC0415

    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    failed = {}
    for name in names:
        try:
            importlib.import_module(name).load()
        except Exception as exc:  # noqa: BLE001 -- whatever stops a kernel is its answer
            failed[name] = str(exc) or type(exc).__name__
    return failed
