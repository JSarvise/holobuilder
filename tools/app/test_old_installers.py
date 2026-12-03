"""The installers already on users' PCs, against the version.json a release publishes now: run from their
own source, one of each kind there has been, they stop before they touch anything, whether they are
updating, trying again or reinstalling, and also over the folder where an update of theirs left the only
copy of the user's data. The same runs against a version.json as it used to be are what that prevents.

Their source is read from the git history; a copy without it (the public repository) skips this."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import installer as ins
import pytest
import rehearse_update as ru
from test_installer_swap import USER, code, everything, lay, mine, version
from test_update import package

REPO = Path(ins.__file__).resolve().parents[2]
GENERATIONS = {
    "the first one": "e1d1312d",
    "0.1.x, with setup_min": "20186a8a",
    "0.2.0": "fca64fbb",
    "0.2.23": "eb8af025",
}
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the installer is Windows only")


@pytest.fixture(params=GENERATIONS.values(), ids=GENERATIONS.keys())
def modules(request, tmp_path) -> Path:
    """An old installer's own modules."""
    into = tmp_path / "old-installer"
    into.mkdir()
    for name in ru.OLD_MODULES:
        shown = subprocess.run(
            ["git", "show", f"{request.param}:tools/app/{name}"], cwd=REPO, capture_output=True, check=False
        )
        if shown.returncode == 0:
            (into / name).write_bytes(shown.stdout)
        elif name == "installer.py":
            pytest.skip(f"{request.param} is not in this copy's history")
    return into


@pytest.fixture
def place(tmp_path):
    """(the install of 0.2.23 with its user's data, the server, the package of 0.3.0)"""
    d = tmp_path / "Programs" / "holobuilder"
    lay(d, {**code("0.2.23"), **USER})
    lay(d, {"app/state/server_api.json": '{"token": "mine"}'})
    (d / ins.SETUP_NAME).write_text("MZ", "utf8")
    with ru.rehearsal_server(tmp_path) as server:
        yield d, server, package(tmp_path, "0.3.0", code={"app/new.py": "new"})


def half_way(modules: Path, server: ru.ReleaseServer, d: Path, zpath: Path) -> None:
    """Its update, stopped by a file in use as any of them was: the data is out of the app."""
    server.release_before_the_barrier(zpath, "0.3.0", "0.2.23")
    (said,) = ru.run_old_installer(modules, server, "update", d, hold=d / ins.LAUNCHER)
    assert said["step"] == "error" and "PermissionError" in said["message"]
    assert mine(d) == {} and mine(d.parent / ins.LEGACY / "new").items() >= USER.items()


def test_it_stops_before_it_touches_anything(modules, place):
    d, server, zpath = place
    half_way(modules, server, d, zpath)
    server.release(zpath, "0.3.0", "0.2.23")
    before = ins.index(d.parent)
    said = ru.run_old_installer(modules, server, "update", d, runs=2)
    said += ru.run_old_installer(modules, server, "install", d, runs=2)
    for last in said:
        # where it works out the room it needs from the size, or sooner when it knows it is out of date
        assert last["step"] == "error"
        assert "NoneType" in last["message"] or "out of date" in last["message"], last
    assert "NoneType" in said[0]["message"]  # an update never looks at setup_min
    assert ins.index(d.parent) == before
    assert server.asked.count("app/version.json") >= 2 and f"app/{zpath.name}" not in server.asked


def test_without_it_the_same_run_deletes_the_only_copy(modules, place):
    d, server, zpath = place
    half_way(modules, server, d, zpath)
    server.files.pop(f"app/{zpath.name}")  # it would not even have arrived
    (said,) = ru.run_old_installer(modules, server, "update", d)
    assert said["step"] == "error" and "404" in said["message"]
    assert not set(USER.values()) & set(everything(d))


def test_a_whole_install_is_as_it_was(modules, place):
    d, server, zpath = place
    server.release(zpath, "0.3.0", "0.2.23")
    before = ins.index(d.parent)
    for mode in ("update", "install"):
        (said,) = ru.run_old_installer(modules, server, mode, d)
        assert said["step"] == "error"
    assert ins.index(d.parent) == before


def test_this_installer_ends_what_it_left(modules, place):
    d, server, zpath = place
    half_way(modules, server, d, zpath)
    server.release(zpath, "0.3.0", "0.2.23")
    ru.run_installer("install", d)
    assert version(d) == ("0.3.0", "0.3.0") and mine(d).items() >= USER.items()
    (rescue,) = (d / ins.RESCUED).iterdir()
    assert mine(rescue / "left-in-new-1").items() >= USER.items()
    assert (d / ins.SETUP_NAME).read_bytes() == ru.SETUP
