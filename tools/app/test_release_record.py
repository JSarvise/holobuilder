"""What is published is the very file that was built and tried: the record beside the package, the
trial on an install, and every reason `--publish` has to refuse. Tiny packages, folders of their
own, no server, no key."""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import build_app
import installer
import pytest
import release_record as rr
import update_install

NOTES = "## 0.3.0 (2026-12-05)\nA rebuilt optimizer.\n\n### New\n- **One.** Thing.\n"
SOURCES = {name: f"sources of {name}" for name in build_app.cbuild.LIBRARIES}
MANIFEST = {
    "libraries": {name: {"file": f"{name}.dll", "sha256": "ab", "sources": s} for name, s in SOURCES.items()}
}
COMMIT = "c" * 40


def package(folder: Path, version: str = "0.3.0", notes: str = NOTES, **more: str) -> Path:
    path = folder / f"holobuilder-{version}.zip"
    files = {
        rr.VERSION: version,
        rr.CHANGELOG: notes,
        rr.KERNELS: json.dumps(MANIFEST),
        "app/tools/app/launcher.py": version,
        "app/tools/app/ui/app.ico": "",
        "runtime/pythonw.exe": version,
        **more,
    }
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return path


class Channel:
    """The live version.json: 0.2.23, with a 0.2.22 free to go on."""

    target = "test"

    def __init__(self) -> None:
        meta = {"latest": "0.2.23", "min_version": "0.2.22", "sig": ""}
        self.raw, self.kept, self.sent = json.dumps(meta).encode(), [], []

    def put(self, path: Path, name: str, sha256: str) -> str:
        self.sent.append((path, sha256))
        return f"app/{name}"

    def put_setup(self, exe: Path, sha256: str) -> dict:
        route = self.put(exe, exe.name, sha256)
        return {"setup_url": route, "setup_sha256": sha256, "setup_size": exe.stat().st_size}

    def if_any(self) -> bytes:
        return self.raw

    def save(self, raw: bytes) -> str:
        self.kept.append(raw)
        return "kept.json"

    def replace(self, was: bytes, new: bytes) -> None:
        assert was == self.raw
        self.raw = new


@pytest.fixture
def live(monkeypatch):
    import release_channel

    channel = Channel()
    monkeypatch.setattr(build_app, "live_channel", lambda: channel)
    monkeypatch.setattr(release_channel, "read", json.loads)  # no key here: the signature has its tests
    return channel


@pytest.fixture
def ready(tmp_path, monkeypatch):
    """(the package, its installer): built from this checkout, tried, and nothing in the way."""
    built = package(tmp_path)
    exe = tmp_path / "holobuilder-setup.exe"
    exe.write_bytes(b"installer")
    monkeypatch.setattr(build_app, "head", lambda: COMMIT)
    monkeypatch.setattr(build_app, "not_released", list)
    monkeypatch.setattr(build_app, "setup_exe_for_release", lambda: exe)
    monkeypatch.setattr(build_app.cbuild, "source_digest", lambda path: SOURCES[path.stem])
    build_app.record(built, "0.3.0", (COMMIT, []))
    rr.mark_installed(built)
    return built, exe


# ---------------------------------------------------------------- the record
def test_the_record_says_what_was_built(ready):
    built, exe = ready
    record = rr.read(built)
    assert record["sha256"] == rr.sha256(built) and record["size"] == built.stat().st_size
    assert (record["version"], record["commit"], record["problems"]) == ("0.3.0", COMMIT, [])
    assert record["kernels"] == {name: {"sha256": "ab", "sources": s} for name, s in SOURCES.items()}
    assert record["setup_sha256"] == rr.sha256(exe)
    assert record["notes"] == "A rebuilt optimizer."  # the line of the entry inside the package
    assert build_app.publishable(built, "0.3.0") == record


def test_a_package_that_is_not_the_recorded_file_has_no_record(ready):
    built, _exe = ready
    with zipfile.ZipFile(built, "a") as zf:
        zf.writestr("app/extra.txt", "x")
    with pytest.raises(SystemExit, match="SHA-256"):
        build_app.publishable(built, "0.3.0")
    with pytest.raises(SystemExit, match="SHA-256"):
        rr.mark_installed(built)
    assert rr.tried(built) is None
    rr.path_for(built).write_text("{", "utf-8")
    with pytest.raises(SystemExit, match="missing or unreadable"):
        rr.read(built)
    with pytest.raises(SystemExit, match="no package"):
        rr.read(built.with_name("other.zip"))


def test_a_build_says_why_it_cannot_be_published(tmp_path, monkeypatch, capsys):
    """The build itself is fine; what is missing for a release is in its record."""
    built = package(tmp_path, notes="## 0.2.23 (2026-11-26)\n- **Old.**\n")

    def no_installer():
        raise SystemExit("run tools/app/build_setup.py first")

    monkeypatch.setattr(build_app, "head", lambda: COMMIT)
    monkeypatch.setattr(build_app, "not_released", lambda: ["x.py is not as committed"])
    monkeypatch.setattr(build_app, "setup_exe_for_release", no_installer)
    build_app.record(built, "0.3.0", (COMMIT, []))  # x.py was edited while it was being built
    problems = "\n".join(rr.read(built)["problems"])
    for what in ("changed while", "no entry for 0.3.0", "build_setup.py"):
        assert what in problems
    assert "cannot be published" in capsys.readouterr().out


# ---------------------------------------------------------------- what --publish refuses
def edit(built: Path, **fields) -> None:
    record = rr.read(built)
    record.update(fields)
    rr.path_for(built).write_text(json.dumps(record), "utf-8")


@pytest.mark.parametrize(
    "change, why",
    [
        (lambda b, m: edit(b, installed_at=None), "not been tried"),
        (lambda b, m: edit(b, problems=["x.py is not as committed"]), "x.py is not as committed"),
        (lambda b, m: edit(b, commit="d" * 40), "built from commit dddddddddd"),
        (lambda b, m: edit(b, kernels={}), "not the recorded ones"),
        (lambda b, m: edit(b, notes="Another line."), "its notes"),
        (lambda b, m: edit(b, setup_sha256=None), "installer"),
        (lambda b, m: m.setattr(build_app, "head", lambda: "e" * 40), "this checkout is at eeeeeeeeee"),
        (lambda b, m: m.setattr(build_app, "not_released", lambda: ["y.py is not as committed"]), "y.py"),
        (lambda b, m: m.setattr(build_app.cbuild, "source_digest", lambda p: "other"), "not compiled from"),
        (lambda b, m: (b.parent / "holobuilder-setup.exe").write_bytes(b"rebuilt"), "installer"),
    ],
)
def test_anything_that_does_not_match_stops_the_publish(ready, monkeypatch, change, why):
    built, _exe = ready
    for step in ("live_channel", "gate_tests", "check_zip", "publish", "build"):
        monkeypatch.setattr(build_app, step, lambda *a, **k: pytest.fail("went on"))
    monkeypatch.setattr(build_app, "source_version", lambda: "0.3.0")
    change(built, monkeypatch)
    with pytest.raises(SystemExit, match=why):
        build_app.main(["--publish", str(built)])


def test_another_version_than_the_checkouts_stops_it(ready, monkeypatch):
    built, _exe = ready
    monkeypatch.setattr(build_app, "source_version", lambda: "0.3.1")
    with pytest.raises(SystemExit, match="declares 0.3.1"):
        build_app.main(["--publish", str(built)])


def test_publishing_never_makes_anyone_update(ready, live, monkeypatch):
    """The live file lets a 0.2.22 go on: naming 0.2.23 would stop it."""
    built, _exe = ready
    monkeypatch.setattr(build_app, "source_version", lambda: "0.3.0")
    for step in ("gate_tests", "check_zip", "publish"):
        monkeypatch.setattr(build_app, step, lambda *a, **k: pytest.fail("went on"))
    with pytest.raises(SystemExit, match="comes out optional"):
        build_app.main(["--publish", str(built), "--min-version", "0.2.23"])


def test_publish_checks_then_uploads_that_same_file_and_builds_nothing(ready, live, monkeypatch):
    built, _exe = ready
    before = built.read_bytes()
    steps: list = []
    monkeypatch.setattr(build_app, "source_version", lambda: "0.3.0")
    monkeypatch.setattr(build_app, "build", lambda *a, **k: pytest.fail("built"))
    monkeypatch.setattr(build_app, "gate_tests", lambda: steps.append("tests"))
    monkeypatch.setattr(build_app, "check_zip", lambda z: steps.append(("checks", z)))
    monkeypatch.setattr(build_app, "publish", lambda *a: steps.append(a))
    assert build_app.main(["--publish", str(built)]) == 0
    assert steps[:2] == ["tests", ("checks", built)]
    assert steps[2] == (built, rr.read(built), "0.2.22", live, live.raw)  # who must update stays as it was
    assert built.read_bytes() == before


def test_what_is_signed_is_the_record_and_a_late_change_stops_it(ready, live, monkeypatch):
    import release_channel
    import signing

    built, exe = ready
    monkeypatch.setattr(signing, "sign", lambda data: "signed")
    rec, was = rr.read(built), live.raw
    build_app.publish(built, rec, "0.2.22", live, was)
    meta = json.loads(live.raw)
    assert live.kept == [was]
    assert (meta["latest"], meta["min_version"], meta["notes"]) == ("0.3.0", "0.2.22", "A rebuilt optimizer.")
    assert (meta["package"]["sha256"], meta["setup_sha256"]) == (rr.sha256(built), rr.sha256(exe))
    assert meta["package"]["size"] == built.stat().st_size and release_channel.barrier_problems(meta) == []
    assert live.sent == [(built, rec["sha256"]), (exe, rec["setup_sha256"])]  # before it names them
    live.sent.clear()
    exe.write_bytes(b"rebuilt")
    with pytest.raises(SystemExit, match="nothing published"):
        build_app.publish(built, rec, "0.2.22", live, live.raw)
    assert live.sent == [] and json.loads(live.raw) == meta


def test_a_tried_package_is_not_built_over(ready, monkeypatch):
    built, _exe = ready
    built_again: list = []
    monkeypatch.setattr(build_app, "source_version", lambda: "0.3.0")
    monkeypatch.setattr(build_app, "BUILD", built.parent)
    monkeypatch.setattr(build_app, "build", lambda *a: built_again.append(1))
    with pytest.raises(SystemExit, match="would replace it"):
        build_app.main([])
    rr.mark_installed(built, False)
    assert build_app.main([]) == 0 and built_again == [1]
    built.write_bytes(b"a build that was cut short")
    assert build_app.main([]) == 0 and built_again == [1, 1]


# ---------------------------------------------------------------- the trial on an install
@pytest.fixture
def install(tmp_path, monkeypatch):
    """An install of 0.2.23 with its user's data."""
    monkeypatch.setenv("HB_SETUP_NO_REGISTRY", "1")
    folder = tmp_path / "install"
    with zipfile.ZipFile(package(tmp_path, "0.2.23", **{"app/old.py": "x"})) as zf:
        zf.extractall(folder)
    for rel in ("app/state/collection.json", "app/data/owned.json"):
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text("mine", "utf8")
    monkeypatch.setattr(installer, "registered_dir", lambda: folder)
    monkeypatch.setattr(installer, "RENAME_WAIT_S", 0.05)  # an antivirus lets go of a new file in a moment
    return folder


def run(tmp_path: Path, *args: str) -> int:
    where = [
        "--dir",
        str(tmp_path / "install"),
        "--backups",
        str(tmp_path / "backups"),
        "--build",
        str(tmp_path),
    ]
    return update_install.main([*args, *where])


def test_the_trial_installs_the_recorded_file_and_notes_it(ready, install, tmp_path, capsys):
    built, _exe = ready
    rr.mark_installed(built, False)
    assert run(tmp_path, str(built)) == 0  # a dry run
    assert installer.installed_version(install) == "0.2.23" and rr.tried(built) is None
    assert not (tmp_path / "backups").exists()
    assert run(tmp_path, str(built), "--go") == 0
    assert installer.installed_version(install) == "0.3.0" and rr.tried(built)
    assert not (install / "app" / "old.py").exists()
    assert (install / "app/state/collection.json").read_text("utf8") == "mine"
    assert update_install.differences(install, built) == []
    assert build_app.publishable(built, "0.3.0")
    # and back: the same package has to be tried again
    (backup,) = (tmp_path / "backups").iterdir()
    assert str(backup) in capsys.readouterr().out
    assert run(tmp_path, "--restore", str(backup)) == 0
    assert installer.installed_version(install) == "0.2.23" and (install / "app" / "old.py").is_file()
    with pytest.raises(SystemExit, match="not been tried"):
        build_app.publishable(built, "0.3.0")


def test_a_trial_in_another_folder_does_not_count(ready, install, tmp_path, monkeypatch, capsys):
    built, _exe = ready
    rr.mark_installed(built, False)
    monkeypatch.setattr(installer, "registered_dir", lambda: tmp_path / "the real one")
    assert run(tmp_path, str(built), "--go") == 0
    assert "not count as the trial" in capsys.readouterr().out
    assert installer.installed_version(install) == "0.3.0" and rr.tried(built) is None


def test_the_trial_refuses_another_file_and_an_open_app(ready, install, tmp_path, monkeypatch):
    built, _exe = ready
    rr.mark_installed(built, False)
    with monkeypatch.context() as m:
        m.setattr(installer, "running_in", lambda folder: [1234])
        assert run(tmp_path, str(built), "--go") == 2
    with zipfile.ZipFile(built, "a") as zf:
        zf.writestr("app/extra.txt", "x")
    with pytest.raises(SystemExit, match="SHA-256"):
        run(tmp_path, str(built), "--go")
    assert installer.installed_version(install) == "0.2.23" and not (tmp_path / "backups").exists()
    with pytest.raises(SystemExit):
        update_install.main([])  # neither a package nor a backup


def files(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows keeps an open file's folder in place")
def test_a_trial_with_a_file_in_use_changes_nothing(ready, install, tmp_path):
    built, _exe = ready
    rr.mark_installed(built, False)
    before = files(install)
    with open(install / "app" / "old.py", "rb"):
        assert run(tmp_path, str(built), "--go") == 2
    assert files(install) == before and rr.tried(built) is None


def test_a_restore_that_was_cut_short_can_be_repeated(ready, install, tmp_path, monkeypatch):
    """Cut after the app went aside: there is no app in the folder, and the backup still goes back."""
    built, _exe = ready
    before = files(install)
    assert run(tmp_path, str(built), "--go") == 0
    (backup,) = (tmp_path / "backups").iterdir()
    real, calls = installer.rename, []

    class Cut(BaseException):
        pass

    def rename(src, dst):
        if len(calls) == len(installer.PARTS):
            raise Cut
        calls.append(src)
        real(src, dst)

    with monkeypatch.context() as m:
        m.setattr(installer, "rename", rename)
        with pytest.raises(Cut):
            run(tmp_path, "--restore", str(backup))
    assert not installer.has_app(install)
    assert run(tmp_path, "--restore", str(backup)) == 0
    assert files(install) == before
