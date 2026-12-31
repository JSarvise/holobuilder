"""`cbuild`: one list of kernels, and a library that is never older or other than its sources. A PC
without a compiler (the desktop app's, most clones on Windows) runs the libraries shipped with the
sources, and only those."""

from __future__ import annotations

import ctypes
import hashlib
import importlib
import json
import os
import re
import shutil
import sys
import sysconfig
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import cbuild  # noqa: E402

# The tests that score real charts skip without the game data (a clone, the public CI), so a
# kernel that no longer compiles would only show on a PC with the data. Here every kernel is
# compiled with the contract's flags wherever there is a gcc; on the CI's Linux, which always has
# one, a missing gcc is a failure rather than a skip.
NEEDS_GCC = sys.platform.startswith("linux") and bool(os.environ.get("CI"))
no_gcc = pytest.mark.skipif(
    shutil.which("gcc") is None and not NEEDS_GCC, reason="no gcc to build the kernels"
)
makes_prebuilt = pytest.mark.skipif(
    shutil.which("gcc") is None or sysconfig.get_platform() != cbuild.PREBUILT_PLATFORM,
    reason="the prebuilt libraries are made on Windows x64 with gcc",
)


# ---------------------------------------------------------------- the one list
def test_the_list_is_every_kernel_there_is():
    """Every loader that opens a library is in the list, every C file is a library of it or is
    included by one, and the server enables nothing outside it."""
    loaders = {
        p.stem
        for p in HERE.glob("*.py")
        if not p.name.startswith("test_") and "ctypes.CDLL(str(build()))" in p.read_text("utf-8")
    }
    assert loaders - {"connect"} <= set(cbuild.SHIPPED)  # connect opens a PyDLL
    assert len(set(cbuild.SHIPPED)) == len(cbuild.SHIPPED)
    for name in cbuild.SHIPPED:
        module = importlib.import_module(name)
        owner = importlib.import_module(cbuild.SHARES.get(name, name))
        assert callable(module.load) and owner.LIBRARY == cbuild.library(HERE, owner.SOURCE.stem)
    assert {importlib.import_module(n).SOURCE.stem for n in cbuild.LIBRARIES} == set(cbuild.LIBRARIES)
    compiled = {p.name for name in cbuild.LIBRARIES for p in cbuild.sources(HERE / f"{name}.c")}
    assert compiled == {p.name for p in (*HERE.glob("*.c"), *HERE.glob("*.h"))}
    router = (HERE.parent / "hbweb" / "router.py").read_text("utf-8")
    assert set(re.findall(r"^    (\w+)\.enable\(\)", router, re.M)) <= set(cbuild.KERNELS)


def test_a_librarys_sources_are_the_files_it_includes_too(tmp_path):
    (tmp_path / "k.c").write_text('#include <math.h>\n#include "a.h"\n', "ascii")
    (tmp_path / "a.h").write_text('  # include "b.h"\n// #include "no.h"\n', "ascii")
    (tmp_path / "b.h").write_text("int x;\n", "ascii")
    assert [p.name for p in cbuild.sources(tmp_path / "k.c")] == ["a.h", "b.h", "k.c"]
    assert "score_batch.h" in {p.name for p in cbuild.sources(HERE / "cdvar.c")}  # through notewalk.c


# ---------------------------------------------------------------- without a compiler
def kernel(tmp_path: Path) -> tuple[Path, Path]:
    """A kernel with a header and, beside it, a "library" the manifest says came from them."""
    source = tmp_path / "k.c"
    source.write_bytes(b'#include "k.h"\nint x;\n')
    (tmp_path / "k.h").write_bytes(b"int y;\n")
    folder = tmp_path / cbuild.PREBUILT
    folder.mkdir()
    (folder / "k.dll").write_bytes(b"library")
    manifest = {
        "platform": sysconfig.get_platform(),
        "libraries": {
            "k": {
                "file": "k.dll",
                "sha256": hashlib.sha256(b"library").hexdigest(),
                "sources": cbuild.source_digest(source),
            }
        },
    }
    (folder / cbuild.MANIFEST).write_text(json.dumps(manifest), "utf-8")
    return source, folder / "k.dll"


@pytest.fixture
def without_gcc(monkeypatch):
    monkeypatch.setattr(cbuild.shutil, "which", lambda name: None)


def test_the_shipped_library_is_used_whatever_the_files_times_are(tmp_path, without_gcc):
    """An extraction or a `git pull` stamps each file as it writes it."""
    source, shipped = kernel(tmp_path)
    os.utime(shipped, (1_000_000, 1_000_000))
    assert cbuild.build(source, tmp_path / "k.dll", "test") == shipped
    # a library this PC compiled once, from whatever sources it had then, does not get in the way
    (tmp_path / "k.dll").write_bytes(b"older")
    assert cbuild.build(source, tmp_path / "k.dll", "test") == shipped


def test_a_clone_with_windows_line_endings_has_the_same_sources(tmp_path, without_gcc):
    source, shipped = kernel(tmp_path)
    for path in (source, tmp_path / "k.h"):
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert cbuild.build(source, tmp_path / "k.dll", "test") == shipped


@pytest.mark.parametrize("changed", ["k.c", "k.h", "prebuilt/k.dll", "prebuilt/kernels.json"])
def test_a_shipped_library_never_stands_for_other_sources(tmp_path, without_gcc, changed):
    source, _shipped = kernel(tmp_path)
    (tmp_path / changed).write_bytes((tmp_path / changed).read_bytes() + b"x")
    assert cbuild.prebuilt(source) is None
    with pytest.raises(cbuild.KernelUnavailable, match="no gcc"):
        cbuild.build(source, tmp_path / "k.dll", "test")


def test_a_shipped_library_is_for_its_own_platform(tmp_path):
    source, shipped = kernel(tmp_path)
    assert cbuild.prebuilt(source) == shipped
    assert cbuild.prebuilt(source, "win-arm64") is None


@pytest.mark.parametrize("by_content", [False, True])
def test_without_a_compiler_a_library_of_other_sources_is_an_error(
    tmp_path, without_gcc, monkeypatch, by_content
):
    monkeypatch.setattr(cbuild, "BY_CONTENT", by_content)
    source, target = tmp_path / "k.c", tmp_path / "k.lib"
    source.write_text('#include "k.h"\n', "ascii")
    (tmp_path / "k.h").write_text("int x;\n", "ascii")
    with pytest.raises(cbuild.KernelUnavailable, match="no gcc"):
        cbuild.build(source, target, "test")
    target.write_bytes(b"library")
    cbuild._made_from(target).write_text(cbuild.source_digest(source), "ascii")
    for path in (source, tmp_path / "k.h"):
        os.utime(path, (1_000_000, 1_000_000))
    assert cbuild.build(source, target, "test") == target
    # a file it includes: newer, or (from a ZIP with old dates) only different
    (tmp_path / "k.h").write_text("int other;\n", "ascii")
    later = target.stat().st_mtime + (-1_000_000 if by_content else 5)
    os.utime(tmp_path / "k.h", (later, later))
    with pytest.raises(cbuild.KernelUnavailable, match="not of these sources"):
        cbuild.build(source, target, "test")


@no_gcc
def test_a_library_compiled_by_content_is_compiled_once(tmp_path, monkeypatch):
    monkeypatch.setattr(cbuild, "BY_CONTENT", True)
    source = tmp_path / "k.c"
    source.write_text("double one(void) { return 1.0; }\n", "ascii")
    target = cbuild.library(tmp_path, "k")
    cbuild.build(source, target, "test")
    os.utime(source, (4_000_000_000, 4_000_000_000))  # touched, the same
    monkeypatch.setattr(cbuild.subprocess, "run", lambda *a, **k: pytest.fail("compiled again"))
    assert cbuild.build(source, target, "test") == target


def test_load_all_names_every_kernel_that_is_missing(monkeypatch):
    import lawmerge

    def gone():
        raise cbuild.KernelUnavailable("gone")

    monkeypatch.setattr(lawmerge, "load", gone)
    assert cbuild.load_all(("lawmerge",)) == {"lawmerge": "gone"}
    assert cbuild.load_all(()) == {}


# ---------------------------------------------------------------- with one
@no_gcc
@pytest.mark.parametrize("name", cbuild.LIBRARIES)
def test_every_library_compiles_and_exports_what_its_loaders_bind(name, tmp_path):
    module = importlib.import_module(name)
    library = cbuild.build(module.SOURCE, cbuild.library(tmp_path, name), name, force=True)
    lib = ctypes.CDLL(str(library))
    for loader in (name, *(n for n, owner in cbuild.SHARES.items() if owner == name)):
        text = (HERE / f"{loader}.py").read_text("utf-8")
        bound = set(re.findall(r"lib\.(h[bd]_\w+)\.(?:restype|argtypes)", text))
        assert bound, f"{loader}.py binds no kernel function"
        for symbol in sorted(bound):
            assert hasattr(lib, symbol), f"{loader}: the compiled library has no {symbol}"


@no_gcc
def test_every_kernel_answers_as_the_python_it_replaces():
    import selfcheck

    assert set(selfcheck.CHECKS) == set(cbuild.SHIPPED)
    assert selfcheck.run() == dict.fromkeys(cbuild.SHIPPED, "")


@pytest.fixture(scope="module")
def sources_copy(tmp_path_factory):
    """The kernels' sources alone, with their shipped libraries made from them."""
    if shutil.which("gcc") is None or sysconfig.get_platform() != cbuild.PREBUILT_PLATFORM:
        pytest.skip("the prebuilt libraries are made on Windows x64 with gcc")
    folder = tmp_path_factory.mktemp("kernel")
    for path in (*HERE.glob("*.c"), *HERE.glob("*.h")):
        shutil.copy(path, folder)
    cbuild.write_prebuilt(folder / cbuild.PREBUILT, folder)
    return folder


@makes_prebuilt
def test_the_same_sources_make_the_same_shipped_files(sources_copy, tmp_path):
    again = cbuild.write_prebuilt(tmp_path / "again", sources_copy)
    first = sources_copy / cbuild.PREBUILT
    assert {p.name: p.read_bytes() for p in again.iterdir()} == {
        p.name: p.read_bytes() for p in first.iterdir()
    }


@makes_prebuilt
def test_a_shipped_set_that_is_not_exactly_the_list_is_refused(sources_copy, tmp_path):
    folder = tmp_path / "kernel"
    assert cbuild.prebuilt_problems(sources_copy) == []
    assert len(cbuild.prebuilt_problems(tmp_path)) == len(cbuild.LIBRARIES) + 1

    def problems(change) -> list[str]:
        shutil.rmtree(folder, ignore_errors=True)
        shutil.copytree(sources_copy, folder)
        change()
        return cbuild.prebuilt_problems(folder)

    made = folder / cbuild.PREBUILT
    assert problems(lambda: (made / "planfast.dll").unlink()) == ["prebuilt/planfast.dll is missing"]
    assert problems(lambda: (made / "extra.dll").write_bytes(b"x")) == [
        "prebuilt/extra.dll belongs to no kernel"
    ]
    # a header three libraries are made from
    assert problems(lambda: (folder / "score_batch.h").write_bytes(b"int changed;\n")) == [
        "prebuilt/notewalk.dll was not compiled from the sources beside it",
        "prebuilt/cdvar.dll was not compiled from the sources beside it",
        "prebuilt/teambuy.dll was not compiled from the sources beside it",
    ]
