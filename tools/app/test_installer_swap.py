"""An update stopped anywhere loses nothing of the user's, and there is never an app to open without its
data: a rename Windows denies, a power cut between any two steps, another while the first is being put
in order, two installers at once, files that cannot be read, and the folder an installer before 1.0.1
left half-way. Every case compares the bytes of the user's files. The old installers themselves are in
`test_old_installers.py`."""

from __future__ import annotations

import ast
import contextlib
import itertools
import json
import os
import subprocess
import sys
import threading
import zipfile
from pathlib import Path

import installer as ins
import pytest
import rehearse_update as ru

USER = {
    "app/state/collection.json": "my cards",
    "app/state/app_settings.json": "my settings",
    "app/state/webview/EBWebView/Default/Local Storage/leveldb/000003.log": "my options",
    "app/tools/recon/proxy/dumps/board_state.json": "my boards",
    "app/tools/recon/proxy/dumps/.content/manifest.json": "synced",
    "app/data/owned.json": "my account",
    "app/data/gacha/pulls.jsonl": "my pulls",
}
LEAVE_FOLDERS = ins.leave_folders  # the real one: conftest.py puts another in its place
STEPS = 8  # runtime and app aside, four pieces of data, app and runtime in place
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the installer is Windows only")


class Cut(BaseException):
    """The power goes: nothing after it runs, what undoes a failed step included."""


def lay(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, "utf8")


def code(version: str) -> dict[str, str]:
    return {
        "app/tools/app/launcher.py": version,
        "app/tools/app/VERSION": version,
        "app/data/cards.json": version,
        "runtime/pythonw.exe": version,
    }


def snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): p.read_text("utf8")
        for part in ins.PARTS
        for p in (root / part).rglob("*")
        if p.is_file()
    }


def mine(root: Path) -> dict[str, str]:
    return {rel: text for rel, text in snapshot(root).items() if rel.startswith(tuple(ins.PRESERVE))}


def version(root: Path) -> tuple[str, str]:
    """(the app's, the runtime's)"""
    files = snapshot(root)
    return files["app/tools/app/VERSION"], files["runtime/pythonw.exe"]


def opens(d: Path) -> bool:
    """What its shortcut runs is there."""
    return (d / "runtime/pythonw.exe").is_file() and (d / ins.LAUNCHER).is_file()


def everything(d: Path) -> list[str]:
    """Every file there is, in the install and beside it, by what it says."""
    return sorted(p.read_text("utf8") for p in d.parent.rglob("*") if p.is_file())


def nothing_lost(d: Path) -> bool:
    return set(USER.values()) <= set(everything(d))


@pytest.fixture
def place(tmp_path, monkeypatch):
    """Makes (an install of 0.2.23 with its user's data, the run with 0.3.0 unpacked in it)."""
    monkeypatch.setattr(ins, "RENAME_WAIT_S", 0.05)  # an antivirus lets go of a new file in a moment
    count = itertools.count()

    def make() -> tuple[Path, Path]:
        d = tmp_path / str(next(count)) / "holobuilder"
        lay(d, {**code("0.2.23"), **USER})
        with ins.only_one():
            ins.write_marker(d, True)
        return d, unpack(d)

    return make


def unpack(d: Path) -> Path:
    """What a run does before the swap."""
    with ins.only_one():
        run = ins.new_run(d)
    lay(run / ins.NEW, code("0.3.0"))
    return run


def swap(d: Path, run: Path) -> None:
    with ins.only_one():
        ins.swap(d, run)


def recover(d: Path, mine: bool | None = True) -> list[str]:
    """With the person's yes to what is beside the install, if there is anything."""
    with ins.only_one():
        return ins.recover(d, mine)


def stop_at(monkeypatch, step: int, how: BaseException, *, for_good: bool) -> None:
    """The renames go wrong from number `step` on (`for_good`), or only that one."""
    real, count = ins.rename, itertools.count()

    def rename(src: Path, dst: Path) -> None:
        now = next(count)
        if now == step or (for_good and now > step):
            raise how
        real(src, dst)

    monkeypatch.setattr(ins, "rename", rename)


def cut_swap(monkeypatch, d: Path, run: Path, step: int) -> None:
    with monkeypatch.context() as m:
        stop_at(m, step, Cut(), for_good=True)
        with contextlib.suppress(Cut):
            swap(d, run)


# ---------------------------------------------------------------- one that goes well, one denied
def test_a_whole_update_takes_the_data_along(place):
    d, run = place()
    swap(d, run)
    assert version(d) == ("0.3.0", "0.3.0") and mine(d) == USER
    with ins.only_one():
        ins.retire(run)
    assert not (d / ins.RUNS).exists()
    assert recover(d) == []


@pytest.mark.parametrize("step", range(STEPS))
def test_a_denied_rename_leaves_everything_as_it_was(place, monkeypatch, step):
    d, run = place()
    before = snapshot(d)
    with monkeypatch.context() as m:
        stop_at(m, step, PermissionError("in use"), for_good=False)
        with pytest.raises(ins.Stopped, match="Close holobuilder"):
            swap(d, run)
    assert snapshot(d) == before and ins.untouched(run)
    swap(d, unpack(d))  # "Try again"
    assert version(d) == ("0.3.0", "0.3.0") and mine(d) == USER


# ---------------------------------------------------------------- the power goes
@pytest.mark.parametrize("step", range(STEPS + 1))
def test_a_power_cut_between_any_two_steps_is_put_in_order(place, monkeypatch, step):
    d, run = place()
    before = snapshot(d)
    cut_swap(monkeypatch, d, run, step)
    assert opens(d) == (step in (0, STEPS))  # there is never an app that opens without its data
    assert nothing_lost(d) and ins.interrupted(d) == (0 < step < STEPS)
    assert recover(d) == []
    if step < STEPS - 1:
        assert snapshot(d) == before
    else:  # only the runtime was missing: the new app is finished
        assert version(d) == ("0.3.0", "0.3.0")
    assert mine(d) == USER and not (d / ins.RUNS).exists()
    swap(d, unpack(d))  # and the run goes on from there
    assert version(d) == ("0.3.0", "0.3.0") and mine(d) == USER


@pytest.mark.parametrize("step", range(1, STEPS))
@pytest.mark.parametrize("second", range(STEPS + 1))
def test_a_second_cut_while_the_first_is_put_in_order(place, monkeypatch, step, second):
    d, run = place()
    cut_swap(monkeypatch, d, run, step)
    with monkeypatch.context() as m:
        stop_at(m, second, Cut(), for_good=True)
        with contextlib.suppress(Cut):
            recover(d)
    assert nothing_lost(d) and (not opens(d) or mine(d) == USER)
    assert recover(d) == []
    assert mine(d) == USER and len(set(version(d))) == 1 and not (d / ins.RUNS).exists()


def test_a_first_install_cut_half_way_is_begun_again(tmp_path, monkeypatch):
    for step in (0, 1, 2):
        d = tmp_path / str(step) / "holobuilder"
        d.mkdir(parents=True)
        with ins.only_one():
            ins.write_marker(d, True)
        cut_swap(monkeypatch, d, unpack(d), step)
        assert recover(d) == [] and not (d / ins.RUNS).exists()
        if not opens(d):
            swap(d, unpack(d))
        assert version(d) == ("0.3.0", "0.3.0")


def test_a_finished_run_that_could_not_be_deleted_is_never_taken_for_a_cut_one(place, monkeypatch):
    """An antivirus keeps its old app in use, and the next update is cut: the old app of the one before
    is there too, and is not what goes back."""
    d, run = place()
    real = ins.rename

    def held(src: Path, dst: Path) -> None:
        if "trash" in dst.name:
            raise PermissionError("in use")
        real(src, dst)

    with monkeypatch.context() as m:
        m.setattr(ins, "rename", held)
        swap(d, run)
        with ins.only_one():
            ins.retire(run)
        assert (run / ins.OLD / "app").is_dir() and ins.runs(d) == []
    for step in range(1, STEPS):
        second = unpack(d)
        lay(second / ins.NEW, code("0.3.1"))
        cut_swap(monkeypatch, d, second, step)
        with monkeypatch.context() as m:
            m.setattr(ins, "rename", held)
            recover(d)
        assert (
            version(d) == (("0.3.0", "0.3.0") if step < STEPS - 1 else ("0.3.1", "0.3.1")) and mine(d) == USER
        )
    assert recover(d) == [] and not (d / ins.RUNS).exists()


def test_an_app_opened_just_before_the_first_step_stops_it(place):
    """Windows lets its folder be renamed with the program running."""
    d, run = place()
    (d / "runtime/pythonw.exe").unlink()
    ins.shutil.copy2(Path(os.environ["SystemRoot"]) / "System32" / "PING.EXE", d / "runtime/pythonw.exe")
    before = [ins.index(d / part) for part in ins.PARTS]
    app = subprocess.Popen(
        [d / "runtime/pythonw.exe", "-n", "60", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        creationflags=0x08000000,
    )
    try:
        assert ins.running_in(d / "runtime") == [app.pid]
        with pytest.raises(ins.Stopped, match="opened just now"):
            swap(d, run)
        assert app.poll() is None and [ins.index(d / part) for part in ins.PARTS] == before
    finally:
        app.kill()
        app.wait()


# ---------------------------------------------------------------- two installers at once
def test_the_second_of_two_installers_changes_nothing(place, monkeypatch):
    """The second one finds a work folder with nothing in it, the first moves the app there, and the
    second deletes it: that cannot be when only one works at a time."""
    monkeypatch.setattr(ins, "LOCK_WAIT_S", 0.1)
    d, run = place()
    begun, go_on = threading.Event(), threading.Event()
    real = ins.rename

    def slow(src: Path, dst: Path) -> None:
        real(src, dst)
        begun.set()
        go_on.wait(20)

    monkeypatch.setattr(ins, "rename", slow)
    first = threading.Thread(target=swap, args=(d, run))
    first.start()
    try:
        assert begun.wait(20)
        was = sorted(d.parent.rglob("*"))
        for mode in ("install", "update", "uninstall"):
            api, events = ins.Api(mode, None, str(d)), []
            api._emit = lambda **ev: events.append(ev)  # noqa: B023
            api._uninstall() if mode == "uninstall" else api._run()
            assert events == [{"step": "error", "message": ins.BUSY}]
        assert sorted(d.parent.rglob("*")) == was
    finally:
        go_on.set()
        first.join()
    assert version(d) == ("0.3.0", "0.3.0") and mine(d) == USER


HOLDER = """
import sys
sys.path.insert(0, sys.argv[1])
import installer
installer.LOCK = sys.argv[2]
with installer.only_one():
    print("got it", flush=True)
    sys.stdin.readline()
"""


def test_the_lock_is_the_whole_pcs_and_goes_with_its_process(monkeypatch):
    monkeypatch.setattr(ins, "LOCK_WAIT_S", 0.1)
    other = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(Path(ins.__file__).parent), ins.LOCK],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert other.stdout and other.stdout.readline().strip() == "got it"
    with pytest.raises(ins.Stopped, match="Another holobuilder setup"), ins.only_one():
        pytest.fail("two at once")
    import ctypes

    k32 = ctypes.WinDLL("kernel32")
    k32.CreateMutexW.restype = ctypes.c_void_p
    mutex = k32.CreateMutexW(
        None, False, ins.LOCK
    )  # as one more that waits for it: the lock outlives its holder
    other.kill()  # as when its window is ended half-way
    other.communicate()
    try:
        for _again in range(2):
            with ins.only_one():
                pass
    finally:
        k32.CloseHandle(ctypes.c_void_p(mutex))


def test_a_lock_windows_does_not_give_is_not_said_to_be_another_setup():
    import ctypes

    k32 = ctypes.WinDLL("kernel32")
    k32.CreateEventW.restype = ctypes.c_void_p
    event = k32.CreateEventW(None, False, False, ins.LOCK)  # something that is no lock has its name
    try:
        with pytest.raises(ins.Stopped, match="did not let setup make sure.*error 6"), ins.only_one():
            pytest.fail("without the lock")
    finally:
        k32.CloseHandle(ctypes.c_void_p(event))
    with ins.only_one():
        pass


def test_nothing_is_changed_outside_the_lock(place):
    d, run = place()
    for change in (
        lambda: ins.swap(d, run),
        lambda: ins.recover(d),
        lambda: ins.rename(d / "app", d / "x"),
        lambda: ins.retire(run),
        lambda: ins.clear(d),
        lambda: ins.new_run(d),
    ):
        with pytest.raises(RuntimeError, match="only_one"):
            change()


def test_another_setup_window_stops_it(place, monkeypatch):
    """One from before 1.0.1 takes no lock."""
    d, _run = place()
    here = os.path.normcase(sys.executable)
    old = os.path.normcase(r"C:\Users\x\Downloads\holobuilder-setup (1).exe")
    monkeypatch.setattr(ins, "FROZEN", True)
    monkeypatch.setattr(ins, "_programs", lambda: {1: here, 2: os.path.normcase(r"C:\x\notepad.exe")})
    assert ins.other_setups() == []
    monkeypatch.setattr(ins, "_programs", lambda: {1: here, 2: old})
    assert ins.other_setups() == [2]
    before = everything(d)
    with pytest.raises(ru.Failed, match="Another holobuilder setup"):
        ru.run_installer("update", d)
    assert everything(d) == before


# ---------------------------------------------------------------- what an installer before 1.0.1 left
def left_half_way(d: Path, done: int) -> Path:
    """The steps of the 0.2.23 installer, the first `done` of them: the data out of the app and into
    the folder the next run deletes, then each part replaced."""
    work = d.parent / ins.LEGACY
    lay(work / "new", code("0.3.0"))
    (work / "old").mkdir()
    steps = [(d / rel, work / "new" / rel) for rel in ins.PRESERVE]
    for part in ("app", "runtime"):
        steps += [(d / part, work / "old" / part), (work / "new" / part, d / part)]
    assert len(steps) == STEPS
    for src, dst in steps[:done]:
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.replace(src, dst)
    return work


@pytest.fixture
def old_place(place):
    """An install of 0.2.23 as its own installer makes it: nothing of this one's."""

    def make() -> Path:
        d, run = place()
        with ins.only_one():
            ins.retire(run)
        (d / ins.SETUP_NAME).write_text("MZ", "utf8")
        (d / ins.MARKER).unlink()  # the first ones made none
        return d

    return make


@pytest.fixture
def release(old_place, tmp_path, monkeypatch):
    """(the install, its server): 0.3.0 published, no shortcut made."""
    d = old_place()
    package = tmp_path / "holobuilder-0.3.0.zip"
    with zipfile.ZipFile(package, "w") as zf:
        for name, text in code("0.3.0").items():
            zf.writestr(name, text)
    monkeypatch.setattr(ins, "make_shortcut", lambda *a: None)
    with ru.rehearsal_server(tmp_path) as server:
        server.release(package, "0.3.0", "0.2.23")
        server.package = package.name
        yield d, server


@pytest.mark.parametrize("done", range(STEPS + 1))
def test_the_data_an_old_installer_left_outside_is_put_back(old_place, done):
    d = old_place()
    work = left_half_way(d, done)
    outside = {rel: text for rel, text in mine(work / "new").items()}
    notes = recover(d)
    assert mine(d) == USER and not ins.legacy(d)
    (rescue,) = (d / ins.RESCUED).iterdir() if outside else [None]
    if rescue is not None:
        assert str(rescue) in notes[0] and "checked" in notes[0]
        (found,) = [tree for tree in rescue.iterdir() if tree.is_dir()]
        assert mine(found) == outside  # every copy that was found stays, as it was
    else:
        assert notes == [] and not (d / ins.RESCUED).exists()
    swap(d, unpack(d))
    assert version(d) == ("0.3.0", "0.3.0") and mine(d) == USER


@pytest.mark.parametrize("done", (1, 4, 5))
@pytest.mark.parametrize("cut", range(12))
def test_putting_it_back_can_be_cut_too(old_place, monkeypatch, done, cut):
    d = old_place()
    left_half_way(d, done)
    lay(d, {"app/state/made_since.json": "made since"})  # it was opened without its data
    with monkeypatch.context() as m:
        stop_at(m, cut, Cut(), for_good=True)
        with contextlib.suppress(Cut):
            recover(d)
    assert nothing_lost(d) and "made since" in everything(d)
    assert not opens(d) or cut == 0 or mine(d) == USER  # the first rename takes the runtime away
    recover(d)
    assert mine(d) == USER and "made since" in everything(d)
    assert ins.half_rescued(d) == [] and not (d / ins.RUNS).exists()


def test_the_fullest_copy_is_used_and_every_other_is_kept(old_place):
    """The app was opened without its data after an interrupted update, and wrote its own."""
    d = old_place()
    left_half_way(d, 4)
    again = {"app/state/app_settings.json": "made again", "app/data/owned.json": "one card"}
    lay(d, again)
    had = everything(d)
    (note,) = recover(d)
    assert mine(d) == USER
    (rescue,) = (d / ins.RESCUED).iterdir()
    assert mine(rescue / "was-in-the-app-1") == again and mine(rescue / "left-in-new-1") == USER
    assert [text for text in had if text not in everything(d)] == []


def test_what_has_been_used_since_stays_in_use(old_place):
    d = old_place()
    work = left_half_way(d, 4)
    since = {f"app/state/{i}.json": f"new {i}" for i in range(9)}
    lay(d, since)
    recover(d)
    kept = {rel: text for rel, text in mine(d).items() if rel.startswith("app/state/")}
    assert kept == since
    assert {rel: text for rel, text in mine(d).items() if rel not in since} == {
        rel: text for rel, text in USER.items() if not rel.startswith("app/state/")
    }
    (rescue,) = (d / ins.RESCUED).iterdir()
    assert mine(rescue / "left-in-new-1") == USER and not ins.legacy(d) and work.is_dir()


def test_the_same_data_in_both_places_is_not_written_over(old_place):
    d = old_place()
    work = d.parent / ins.LEGACY
    lay(work / "new", {**code("0.3.0"), **USER})  # a move that was a copy, cut before it deleted the first
    when = (d / "app/data/owned.json").stat().st_mtime_ns
    recover(d)
    assert mine(d) == USER and (d / "app/data/owned.json").stat().st_mtime_ns == when


def test_a_folder_on_another_disk_is_copied_and_checked(old_place, monkeypatch):
    d = old_place()
    work = left_half_way(d, 4)
    monkeypatch.setattr(ins, "_disk", lambda path: 1 if path == work else 2)
    recover(d)
    assert mine(d) == USER and ins.legacy(d) is None
    (rescue,) = (d / ins.RESCUED).iterdir()
    assert mine(rescue / "left-in-new-1") == USER
    assert mine(d.parent / f"{ins.LEGACY}-{ins.RESCUED}-1/new") == USER  # under a name nothing deletes
    assert recover(d) == []


# ---------------------------------------------------------------- what cannot be read, or is not known
@contextlib.contextmanager
def nobody_else(path: Path):
    """`path` open as Windows lets a program keep a file for itself: nothing else can read it."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32")
    k32.CreateFileW.restype = wintypes.HANDLE
    handle = k32.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
    assert handle != wintypes.HANDLE(-1).value
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    try:
        with pytest.raises(PermissionError):
            path.read_bytes()
        yield
    finally:
        k32.CloseHandle(handle)


def copies(d: Path) -> dict[str, tuple[str, int, str]]:
    return ins.index(d.parent)


@pytest.mark.parametrize("where", ["outside", "in the app"])
def test_a_file_that_cannot_be_read_stops_it_with_everything_where_it_was(old_place, where):
    d = old_place()
    work = left_half_way(d, 3)
    lay(d, {"app/state/app_settings.json": "made again"})
    before = copies(d)
    held = work / "new/app/state/collection.json" if where == "outside" else d / "app/state/app_settings.json"
    with nobody_else(held), pytest.raises(ins.Stopped, match="Nothing was changed"):
        recover(d)
    assert copies(d) == before
    recover(d)
    assert mine(d) == USER


def test_a_folder_that_cannot_be_listed_stops_it_too(old_place, monkeypatch):
    """What the standard ways of walking a folder skip without a word."""
    d = old_place()
    work = left_half_way(d, 4)
    lay(d, {"app/state/app_settings.json": "my settings"})  # what is left to see of the other copy is here
    before, real = copies(d), os.listdir

    def denied(path: str) -> list[str]:
        if str(path).endswith("leveldb") and ins.LEGACY in str(path):
            raise PermissionError(13, "Access is denied", path)
        return real(path)

    with monkeypatch.context() as m:
        m.setattr(ins.os, "listdir", denied)
        with pytest.raises(ins.Stopped, match="Nothing was changed"):
            recover(d)
    assert copies(d) == before and ins.legacy(d) == work


@pytest.mark.parametrize("what", [ins.LEGACY, "state", ins.RUNS])
def test_what_does_not_let_itself_be_seen_is_not_taken_for_absent(old_place, monkeypatch, what):
    d = old_place()
    left_half_way(d, 4)
    before, real = copies(d), os.lstat

    def denied(path, *args, **kwargs):
        if what in Path(path).parts:
            raise PermissionError(13, "Access is denied", str(path))
        return real(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(ins.os, "lstat", denied)
        with pytest.raises(ins.Stopped, match="Nothing was"):
            recover(d)
    assert copies(d) == before


def all_files(root: Path) -> dict[str, bytes]:
    """Without following a link."""
    return {
        os.path.join(where, f): Path(where, f).read_bytes()
        for where, _d, files in os.walk(root)
        for f in files
    }


@pytest.mark.parametrize(
    "link, to",
    [
        ("app/data/gacha", "app/stored-pulls"),  # what it leads to is in what an update deletes
        ("app/data/gacha", "../elsewhere"),
        ("app/data", "app/stored-data"),
        ("app/tools/recon/proxy", "../elsewhere"),
        ("app/state/webview", "app/stored-view"),  # inside what is the user's
        ("app", "../elsewhere"),
    ],
)
def test_a_link_in_the_way_of_the_data_stops_an_ordinary_update(release, link, to):
    import _winapi

    d, server = release
    target = (d / to).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    os.rename(d / link, target)
    _winapi.CreateJunction(str(target), str(d / link))
    assert mine(d) == USER  # the app reads it through the link, as ever
    before = all_files(d.parent)
    for mode in ("update", "install"):
        with pytest.raises(ru.Failed, match="is a link to another place"):
            ru.run_installer(mode, d)
    assert all_files(d.parent) == before and mine(d) == USER and server.asked == []
    with pytest.raises(ins.Stopped, match="is a link"):
        swap(d, unpack(d))
    assert mine(d) == USER and opens(d)
    os.rmdir(d / link)


def test_a_link_in_what_an_old_installer_left_stops_it(old_place, tmp_path):
    import _winapi

    d = old_place()
    work = left_half_way(d, 4)
    (tmp_path / "theirs").mkdir()
    (tmp_path / "theirs/x.txt").write_text("theirs", "utf8")
    _winapi.CreateJunction(str(tmp_path / "theirs"), str(work / "new/app/state/elsewhere"))
    with pytest.raises(ins.Stopped, match="link to another place"):
        recover(d)
    assert not (d / "app/state").exists() and (work / "new/app/state/collection.json").is_file()
    os.rmdir(work / "new/app/state/elsewhere")


def test_nothing_that_is_there_is_written_over(release):
    """Whatever the names of the files an installer makes for itself."""
    d, _server = release
    mine_too = {
        "app/state/server_api.json.part": "mine: not a temporary of anyone's",
        "app/state/server_api.json.tmp": "mine too",
    }
    lay(d, mine_too)
    (d / f".{ins.SETUP_NAME}.{os.getpid()}.new").write_text("mine as well", "utf8")
    (d / f"{ins.MARKER}.part").write_text("and this", "utf8")
    ru.run_installer("update", d)
    assert mine(d).items() >= {**USER, **mine_too}.items()
    assert {"mine as well", "and this"} <= set(everything(d))
    assert json.loads((d / "app/state/server_api.json").read_text("utf8"))["token"] == ru.TOKEN
    assert sorted(p.name for p in (d / "app/state").glob("server_api.json*")) == [
        "server_api.json",
        "server_api.json.part",
        "server_api.json.tmp",
    ]


def test_paths_longer_than_windows_usual_limit(old_place):
    d = old_place()
    rel = "app/state/webview/" + "/".join(["a folder with a long name of the window's storage"] * 5) + "/log"
    os.makedirs(os.path.dirname(ins._long(d / rel)))
    with open(ins._long(d / rel), "w", encoding="utf8") as f:
        f.write("deep")
    assert len(str(d / rel)) > 260
    before = ins.index(d / "app/state")
    left_half_way(d, 4)
    recover(d)
    assert ins.index(d / "app/state") == before
    with ins.only_one():
        ins.shutil.rmtree(ins._long(d.parent))


def test_without_room_for_the_copy_nothing_is_moved(old_place, monkeypatch):
    d = old_place()
    left_half_way(d, 4)
    before = copies(d)
    with monkeypatch.context() as m:
        m.setattr(ins, "free_gb", lambda folder: 0.1)
        with pytest.raises(ins.Stopped, match="Make some room"):
            recover(d)
    assert copies(d) == before


def test_a_copy_that_is_not_the_same_is_not_used(old_place, monkeypatch):
    d = old_place()
    left_half_way(d, 4)

    def damaged(src: str, dst: str) -> None:
        Path(dst).write_text("damaged", "utf8")

    with monkeypatch.context() as m:
        m.setattr(ins.shutil, "copy2", damaged)
        with pytest.raises(ins.Stopped, match="not the same as the original"):
            recover(d)
        assert nothing_lost(d) and not opens(d)
    recover(d)
    assert mine(d) == USER and opens(d)


@pytest.mark.parametrize("answer", [True, False])
@pytest.mark.parametrize("alone", [True, False])
def test_the_person_says_whose_data_it_is(old_place, answer, alone):
    """Nothing in it does: not even being the only install there says that it was this one's."""
    d = old_place()
    left_half_way(d, 4)
    if not alone:
        lay(d.parent / "holobuilder-2", code("0.2.22"))
    before = copies(d)
    with pytest.raises(ins.Whose, match="Was it taken from"):
        recover(d, None)
    assert copies(d) == before
    recover(d, answer)
    assert (mine(d) == USER) is answer and (ins.legacy(d) is None) is answer and nothing_lost(d)


def test_the_data_of_an_install_that_was_deleted_by_hand_can_still_be_taken(old_place):
    d = old_place()
    left_half_way(d, 5)
    ins.shutil.rmtree(d)
    with pytest.raises(ins.Whose):
        recover(d, None)
    recover(d)
    assert mine(d) == USER and ins.install_target_problem(d) is None and not opens(d)
    swap(d, unpack(d))
    assert version(d) == ("0.3.0", "0.3.0") and mine(d) == USER


def test_nothing_with_data_in_it_is_ever_deleted(place):
    for where in ("", "new", "old", "unpacked"):
        d, run = place()
        with ins.only_one():
            ins.retire(run)
        trash = d / ins.RUNS / "trash-1"
        lay(trash / where, {"app/data/owned.json": "the only copy"})
        with ins.only_one():
            ins.clear(d)
        assert (trash / where / "app/data/owned.json").read_text("utf8") == "the only copy"


def test_what_a_package_brings_never_covers_the_users(place):
    d, run = place()
    lay(run / ins.NEW, {"app/data/owned.json": "the package's"})
    swap(d, run)
    assert mine(d) == USER


SWALLOWS = {"exists", "lexists", "is_file", "is_dir", "isfile", "isdir", "rglob", "glob", "iterdir", "walk"}


def test_what_changes_an_install_asks_nothing_that_hides_an_error():
    """`exists`, `is_file`, `rglob` and the like answer "no" for what they were not let see."""
    tree = ast.parse(Path(ins.__file__).read_text("utf8"))
    functions = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    for name in (
        *("there", "names", "has_app", "user_data", "rename", "_free", "new_run", "runs", "untouched"),
        *("retire", "clear", "swap", "_settle", "_out_of_the_way", "index", "_copy", "legacy"),
        *("half_rescued", "interrupted", "whole", "_disk", "_bring_back", "recover", "only_real_folders"),
        *("write_whole", "is_install", "install_target_problem", "write_marker", "_ready", "_install"),
    ):
        used = {n.attr for n in ast.walk(functions[name]) if isinstance(n, ast.Attribute)}
        assert not used & SWALLOWS, name


# ---------------------------------------------------------------- the whole run, on this PC's Windows
def test_a_file_in_use_stops_the_update_and_trying_again_works(release):
    d, _server = release
    before = snapshot(d)
    with open(d / "app" / "tools" / "app" / "launcher.py", "rb"):
        for _attempt in range(2):  # "Try again" with the file still open
            with pytest.raises(ru.Failed, match="Close holobuilder"):
                ru.run_installer("update", d)
            assert snapshot(d) == before
    ru.run_installer("update", d)
    assert version(d) == ("0.3.0", "0.3.0") and mine(d).items() >= USER.items()
    assert not (d / ins.RUNS).exists() and (d / ins.SETUP_NAME).read_bytes() == ru.SETUP


@pytest.mark.parametrize("done", [1, 4, 5, 7])
def test_the_run_puts_back_what_an_old_installer_left_and_then_installs(release, done):
    d, _server = release
    left_half_way(d, done)
    events = ru.run_installer("install", d)
    assert version(d) == ("0.3.0", "0.3.0") and mine(d).items() >= USER.items()
    assert ("Your data is back in the app" in events[-1]["detail"]) is (done < 6)  # from 6 on it was in it


def test_the_data_is_put_back_without_the_server(release, monkeypatch):
    d, _server = release
    left_half_way(d, 4)
    monkeypatch.setattr(ins, "get", lambda *a, **k: pytest.fail("asked the server"))
    events = ru.run_installer("install", d, put_back=True)
    assert mine(d) == USER and opens(d) and events[-1]["app"] is True
    assert "Nothing was waiting" in ru.run_installer("install", d, put_back=True)[-1]["message"]


def test_looking_changes_nothing_and_the_key_comes_with_the_data(release, monkeypatch):
    d, _server = release
    monkeypatch.delenv("HB_SETUP_TOKEN")
    lay(d, {"app/state/server_api.json": '{"token": "mine"}'})
    left_half_way(d, 4)
    before = copies(d)
    api, events = ins.Api("install", None, str(d)), []
    api._emit = lambda **ev: events.append(ev)
    info = api.info()
    assert (api._token, info["status"], info["unfinished"]) == ("", "signed-out", True) and copies(
        d
    ) == before
    api._mine = True  # "Put my data back", and yes
    api._put_back()
    info = api.info()
    assert (api._token, info["status"], info["unfinished"]) == ("mine", "approved", False)
    assert info["download"] > 0 and info["error"] is None


def test_after_a_no_nothing_of_the_others_is_used(release, monkeypatch):
    d, server = release
    monkeypatch.delenv("HB_SETUP_TOKEN")
    other = d.parent / "holobuilder-2"
    lay(other, code("0.2.22"))
    lay(d, {"app/state/server_api.json": '{"token": "of the first one"}'})
    left_half_way(d, 4)  # the first one's
    api, events = ins.Api("install", None, str(other)), []
    api._emit = lambda **ev: events.append(ev)
    assert api.info()["status"] == "signed-out"
    api._run()
    assert events[-1]["step"] == "whose"
    api._mine = False
    api._run()
    assert "Sign in first" in events[-1]["message"] and f"app/{server.package}" not in server.asked
    api._signed = "signed in here"
    api._run()
    assert events[-1]["step"] == "done"
    assert mine(other) == {
        "app/state/server_api.json": json.dumps({"url": server.url, "token": "signed in here"}, indent=1)
    }
    assert ins.legacy(d) and mine(d.parent / ins.LEGACY / "new").items() >= USER.items()


def test_another_folder_is_looked_at_anew(release, monkeypatch):
    d, _server = release
    monkeypatch.delenv("HB_SETUP_TOKEN")
    lay(d, {"app/state/server_api.json": '{"token": "mine"}'})
    api = ins.Api("install", None, str(d))
    assert api._token == "mine"
    api._mine = True
    elsewhere = d.parent.parent / "elsewhere"
    elsewhere.mkdir()

    class Window:
        def create_file_dialog(self, *a, **k):
            return [str(elsewhere)]

    monkeypatch.setitem(sys.modules, "webview", type(sys)("webview"))
    sys.modules["webview"].FOLDER_DIALOG = 1
    api._window = Window()
    assert api.choose_dir() == str(elsewhere / "holobuilder")
    assert (api._token, api._mine) == ("", None)


def test_without_the_server_the_window_still_says_what_is_waiting(release, monkeypatch):
    d, _server = release
    left_half_way(d, 4)

    def offline(*a, **k):
        raise ins.urllib.error.URLError("no network")

    monkeypatch.setattr(ins, "get", offline)
    api = ins.Api("install", None, str(d))
    assert api.local()["unfinished"] is True
    info = api.info()
    assert (info["status"], info["unfinished"], info["latest"]) == ("offline", True, None)
    assert "did not answer" in info["error"]
    ru.run_installer("install", d, put_back=True)
    assert mine(d) == USER and opens(d)


@pytest.mark.parametrize("done", range(5, STEPS))
def test_an_app_that_is_not_whole_is_said_so(release, done):
    """An old installer stopped among its last steps: no app, the new one with the old runtime, or with none."""
    d, _server = release
    left_half_way(d, done)
    api = ins.Api("install", None, str(d))
    assert api.local()["broken"] is True
    said = ru.run_installer("install", d, put_back=True)[-1]
    assert said["app"] is False and "install it again" in said["message"] and mine(d) == USER
    assert api.local()["broken"] is True and api.local()["unfinished"] is False
    ru.run_installer("install", d)
    assert api.local()["broken"] is False
    assert version(d) == ("0.3.0", "0.3.0") and mine(d).items() >= USER.items()


def test_whose_data_it_is_is_asked_in_the_run(release):
    d, _server = release
    left_half_way(d, 4)
    api, events = ins.Api("install", None, str(d)), []
    api._emit = lambda **ev: events.append(ev)
    api._run()
    assert events[-1]["step"] == "whose"
    api._mine = True
    api._run()
    assert events[-1]["step"] == "done" and mine(d).items() >= USER.items()


def test_an_install_whose_runtime_is_gone_is_not_whole(old_place):
    d = old_place()
    assert ins.whole(d)
    ins.shutil.rmtree(d / "runtime")
    assert ins.is_install(d) and not ins.whole(d)


def test_an_app_that_is_still_open_stops_it_before_anything(release, monkeypatch):
    d, server = release
    before = everything(d)
    monkeypatch.setattr(ins, "HAND_WAIT_S", 1)
    monkeypatch.setattr(ins, "running_in", lambda folder: [1234] if folder == d / "runtime" else [])
    with pytest.raises(ru.Failed, match="still open"):
        ru.run_installer("update", d)
    assert everything(d) == before and server.asked == []


def test_every_try_asks_the_server_again(release, tmp_path):
    d, server = release
    good = dict(server.files)
    for wrong, why in (
        ({"package": None}, "does not say which package"),
        ({"setup_min": "9.0.0"}, "out of date"),
        ({"latest": "0.4.0", "sig": None}, "signature"),
    ):
        meta = json.loads(good["app/version.json"]) | wrong
        if "sig" not in wrong:
            meta["sig"] = ru.signing.sign(ru.signing.canonical(meta))
        server.files["app/version.json"] = json.dumps(meta).encode()
        before = everything(d)
        api, events = ins.Api("update", None, str(d)), []
        api._emit = lambda **ev: events.append(ev)  # noqa: B023
        api._run()
        assert events[-1]["step"] == "error" and why in events[-1]["message"] and everything(d) == before
        server.files.update(good)
    api._run()  # the same window, once the server says it right
    assert events[-1]["step"] == "done" and version(d) == ("0.3.0", "0.3.0")


def test_the_processes_of_an_install_are_found_and_left_alone(tmp_path, monkeypatch):
    child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        assert child.pid in ins.running_in(Path(sys.executable).parent)
        assert ins.running_in(tmp_path) == []
        monkeypatch.setattr(ins, "running_in", lambda folder: [child.pid])
        with pytest.raises(ins.Stopped, match="still open"):
            ins.wait_closed(tmp_path, 0)
        assert child.poll() is None
    finally:
        child.communicate(b"\n")


@pytest.mark.parametrize(("pid", "seconds"), [(None, 15), (1234, 120)], ids=["by hand", "from the app"])
def test_a_slow_browser_is_given_time_and_nothing_open_none(release, monkeypatch, pid, seconds):
    d, _server = release
    clock = [0.0]
    monkeypatch.setattr(ins.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ins.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(ins, "wait_pid", lambda pid: None)
    api = ins.Api("update", pid, str(d))
    api._emit = lambda **ev: None
    for closes_at in (0, seconds - 1):
        clock[0] = 0.0
        monkeypatch.setattr(ins, "browsers_in", lambda folder, at=closes_at: [1] if clock[0] < at else [])
        with ins.only_one():
            api._ready(d)
        assert clock[0] == closes_at  # not a moment more than it needs
    clock[0] = 0.0
    monkeypatch.setattr(ins, "browsers_in", lambda folder: [1])
    with pytest.raises(ins.Stopped, match="still open"), ins.only_one():
        api._ready(d)
    assert clock[0] == seconds


# ---------------------------------------------------------------- what has the folder open
@contextlib.contextmanager
def shown(folder: Path):
    """`folder` open as File Explorer has the one a window shows: it shares everything, deleting too."""
    import ctypes

    k32 = ctypes.WinDLL("kernel32")
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [
        *(ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p),
        *(ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p),
    ]
    handle = k32.CreateFileW(str(folder), 1, 7, None, 3, 0x02000000, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)
    try:
        yield
    finally:
        k32.CloseHandle(ctypes.c_void_p(handle))


@pytest.mark.parametrize(
    "hold",
    [
        lambda d: open(d / "app/state/webview/EBWebView/Default/Local Storage/leveldb/000003.log", "rb"),
        lambda d: shown(d / "app/state"),
    ],
    ids=["a file of the window's browser", "a folder a window shows"],
)
def test_what_is_open_inside_the_app_stops_it_and_says_what_to_close(release, hold):
    """The runtime is away already when Windows denies the app: it comes back, and nothing is lost."""
    d, _server = release
    before = snapshot(d)
    with hold(d), pytest.raises(ru.Failed, match=r"WinError (5|32)\]") as said:
        ru.run_installer("update", d)
    assert snapshot(d) == before and ins.runs(d) == []
    for words in (
        "Close holobuilder",
        "File Explorer",
        "antivirus",
        "backup",
        "restart the PC",
        "data is safe",
    ):
        assert words in str(said.value)
    ru.run_installer("update", d)
    assert version(d) == ("0.3.0", "0.3.0") and mine(d).items() >= USER.items()


def test_the_explorer_is_taken_out_before_the_first_step(release, monkeypatch):
    d, _server = release
    done: list[str] = []
    real = ins.swap
    monkeypatch.setattr(ins, "leave_folders", lambda folder: done.append(f"leave {folder}"))
    monkeypatch.setattr(ins, "swap", lambda *a: (done.append("swap"), real(*a)))
    ru.run_installer("update", d)
    assert done == [f"leave {d}", "swap"]


@pytest.mark.parametrize(
    "wrong", [FileNotFoundError("no powershell"), subprocess.TimeoutExpired("powershell", 20)]
)
def test_an_update_goes_on_when_the_explorer_does_not_answer(release, monkeypatch, wrong):
    d, _server = release

    def fail(*a, **k):
        raise wrong

    monkeypatch.setattr(ins, "leave_folders", LEAVE_FOLDERS)
    monkeypatch.setattr(ins.subprocess, "run", fail)
    ru.run_installer("update", d)
    assert version(d) == ("0.3.0", "0.3.0") and mine(d).items() >= USER.items()


@pytest.mark.parametrize("name", ["it's #1 100%41", "Ana\u2019s \u2018one\u2019 \u201atwo\u201b"])
def test_only_the_windows_inside_the_app_or_the_runtime_go_to_the_main_folder(tmp_path, name):
    d = tmp_path / name / "holobuilder"
    d.mkdir(parents=True)
    inside = [d / "app", d / "APP" / "state", d / "runtime" / "Lib"]
    others = [d, d / "application", d / "rescued-data", d.parent / "holobuilder-2" / "app", tmp_path]
    window = (
        "$(New-Object psobject -Property @{{ Document = [pscustomobject]@{{ Folder = [pscustomobject]@{{ "
        "Self = [pscustomobject]@{{ Path = {path} }} }} }} }} | Add-Member -PassThru ScriptMethod Navigate {does})"
    )
    goes = "{ param($to) [Console]::Out.WriteLine($this.Document.Folder.Self.Path + ' > ' + $to); $this.Document.Folder.Self.Path = $to }"
    windows = [window.format(path=ins.ps_quote(str(p)), does=goes) for p in (*inside, *others)]
    windows.insert(0, "[pscustomobject]@{ Document = $null }")  # one that shows no folder
    windows.insert(1, window.format(path=ins.ps_quote(str(d / "app")), does="{ throw 'it does not answer' }"))
    # that one never leaves: the others go all the same, and the wait has an end
    *powershell, script = ins.explorer_command(d, f"@({', '.join(windows)})")
    script = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; " + script  # to read the names back whole
    run = subprocess.run([*powershell, script], capture_output=True, encoding="utf-8", timeout=60)
    assert run.returncode == 0 and run.stderr == ""
    assert run.stdout.splitlines() == [f"{p} > {d}" for p in inside]


def test_the_browser_of_the_apps_window_is_waited_for_and_no_other(tmp_path):
    """WebView2 is one program for every app: only the one with this install's data counts."""
    d = tmp_path / "with a space" / "holobuilder"
    exe = tmp_path / "msedgewebview2.exe"
    ins.shutil.copy2(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe", exe)

    def browser(*args: str) -> subprocess.Popen:
        """The program's name with a browser's arguments; it does nothing until its input ends."""
        return subprocess.Popen(
            [exe, "/d", "/k", "rem", *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            creationflags=0x08000000,
        )

    data = d / ins.WINDOW_DATA
    others = [
        browser(f"--user-data-dir={tmp_path / 'setup' / 'EBWebView'}"),
        browser(f"--user-data-dir={data}-other"),
        browser(f"--user-data-dir={d.parent / 'holobuilder-2' / ins.WINDOW_DATA / 'EBWebView'}"),
        browser("--type=renderer", str(data)),
    ]
    ours = browser("--type=utility", f"--user-data-dir={str(data).upper()}\\EBWebView")
    try:
        assert ins.browsers_in(data) == [ours.pid]
        with pytest.raises(ins.Stopped, match="still open.*restart the PC"):
            ins.wait_closed(d, 0)
        assert ours.poll() is None  # it ends nothing
        threading.Timer(0.5, ours.stdin.close).start()
        ins.wait_closed(d, 30)
        assert ours.wait(10) is not None and [p.poll() for p in others] == [None] * len(others)
    finally:
        for p in (ours, *others):
            p.kill()
            p.wait()
