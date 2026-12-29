"""The package cannot come out incomplete: its kernels are compiled from its own sources and are
exactly the list's, every import of its code is inside, and a borrowed runtime is the build's own."""

from __future__ import annotations

import shutil
import subprocess
import sys
import sysconfig
import zipfile

import build_app
import pytest

from hbuilder import paths

needs_git = pytest.mark.skipif(
    subprocess.run(["git", "rev-parse"], cwd=paths.REPO, capture_output=True).returncode != 0,
    reason="not a git checkout: the build takes the tracked files",
)


@needs_git
def test_the_package_holds_every_kernel_source_and_no_library_of_this_checkout():
    files = set(build_app.app_files())
    folder = build_app.KERNEL.relative_to(paths.REPO).as_posix()
    assert [f for f in files if f.endswith((".dll", ".so"))] == []  # compiled into the package
    for name in build_app.cbuild.SHIPPED:
        assert f"{folder}/{name}.py" in files
    for name in build_app.cbuild.LIBRARIES:
        for path in build_app.cbuild.sources(build_app.KERNEL / f"{name}.c"):
            assert path.relative_to(paths.REPO).as_posix() in files
    assert f"{folder}/selfcheck.py" in files and "tools/app/whats_new.py" in files
    ours = ("release_channel", "release_record", "rehearse_update", "update_install")
    assert {f"tools/app/{name}.py" for name in ours}.isdisjoint(files)


@pytest.mark.parametrize("private", [(), ("tools/app/build_app.py",)])
def test_the_holowork_power_probe_is_not_in_the_package(monkeypatch, private):
    """On made-up file lists, so it holds in every checkout: the publisher's (whose private
    shipped file the package always adds), a copy without git, and the public clone (which has
    neither the probe nor its test)."""
    probe = {"tools/refresh/probe_work_power.py", "tools/refresh/test_probe_work_power.py"}
    listed = sorted(probe | {"tools/refresh/holowork_log.py", "tools/refresh/account_snapshot.py"})
    # what `git ls-files` would list
    monkeypatch.setattr(
        build_app.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "\0".join(listed).encode(), b""),
    )
    monkeypatch.setattr(build_app, "PRIVATE_SHIPPED", private)
    files = build_app.app_files()
    assert {"tools/refresh/holowork_log.py", "tools/refresh/account_snapshot.py"} <= set(files)
    assert probe.isdisjoint(files)


@pytest.mark.skipif(
    shutil.which("gcc") is None or sysconfig.get_platform() != "win-amd64", reason="needs gcc on Windows"
)
def test_the_packages_kernels_are_its_own_and_a_stray_one_stops_the_build(tmp_path):
    folder = tmp_path / build_app.KERNEL.relative_to(paths.REPO)
    folder.mkdir(parents=True)
    for pattern in ("*.c", "*.h"):
        for path in build_app.KERNEL.glob(pattern):
            shutil.copy(path, folder)
    build_app.package_kernels(tmp_path)
    assert build_app.cbuild.prebuilt_problems(folder) == []
    (folder / "old.dll").write_bytes(b"x")
    with pytest.raises(SystemExit, match="old.dll"):
        build_app.package_kernels(tmp_path)


def test_an_import_inside_a_function_counts(tmp_path, monkeypatch):
    app = tmp_path / "app"
    (app / "pkg").mkdir(parents=True)
    (app / "a.py").write_text("import json\nfrom . import b\ndef f():\n    import not_packaged.x\n", "utf8")
    (app / "pkg" / "b.py").write_text("import UnityPy\nfrom not_packaged import y\n", "utf8")
    assert build_app.packaged_imports(app) == {
        "json": ["a.py"],
        "not_packaged": ["a.py", "pkg/b.py"],
        "UnityPy": ["pkg/b.py"],
    }
    real = subprocess.run
    monkeypatch.setattr(build_app.subprocess, "run", lambda cmd, **kw: real([sys.executable, *cmd[1:]], **kw))
    assert build_app.missing_imports(tmp_path) == {"not_packaged": ["a.py", "pkg/b.py"]}
    # one module may go without it, not any
    monkeypatch.setattr(build_app, "OPTIONAL_IMPORTS", {"not_packaged": ("a.py",), "UnityPy": None})
    assert build_app.missing_imports(tmp_path) == {"not_packaged": ["pkg/b.py"]}


@pytest.mark.skipif(sys.platform != "win32", reason="the package's interpreter is a Windows one")
def test_the_holowork_lock_imports_what_each_platform_has(tmp_path, monkeypatch):
    """The lock's other-platform branch is no missing module on the package's interpreter."""
    rel = "tools/refresh/holowork_log.py"
    target = tmp_path / "app" / rel
    target.parent.mkdir(parents=True)
    shutil.copy(paths.REPO / rel, target)
    real = subprocess.run
    monkeypatch.setattr(build_app.subprocess, "run", lambda cmd, **kw: real([sys.executable, *cmd[1:]], **kw))
    assert {"fcntl", "msvcrt"}.isdisjoint(build_app.missing_imports(tmp_path))


def test_a_borrowed_runtime_must_be_the_builds_own(tmp_path, monkeypatch):
    """--runtime-from: the packages at the build's versions, its import paths, its Python."""
    package = tmp_path / "holobuilder-0.0.1.zip"

    def made(packages: list[str], import_paths: list[str], start: str = build_app.SITECUSTOMIZE) -> None:
        with zipfile.ZipFile(package, "w") as zf:
            zf.writestr("app/x.py", "")
            zf.writestr("runtime/python.exe", "")
            zf.writestr("runtime/Lib/site-packages/sitecustomize.py", start)
            zf.writestr("runtime/python315._pth", "\n".join(["python315.zip", ".", *import_paths]))
            for p in packages:
                name, _, version = p.partition("==")
                zf.writestr(f"runtime/Lib/site-packages/{name}-{version}.dist-info/METADATA", "")

    class Ran:
        stdout = build_app.PY_VERSION + "\n"

    monkeypatch.setattr(build_app.subprocess, "run", lambda *a, **k: Ran())
    made(build_app.PACKAGES, build_app.APP_PATHS)
    build_app.runtime_from(package, tmp_path / "one" / "runtime")
    assert not (tmp_path / "one" / "app").exists()
    made([p.replace("highspy==", "highspy==0") for p in build_app.PACKAGES], build_app.APP_PATHS[1:])
    with pytest.raises(SystemExit) as stopped:
        build_app.runtime_from(package, tmp_path / "two" / "runtime")
    assert "highspy" in str(stopped.value) and build_app.APP_PATHS[0] in str(stopped.value)
    made(build_app.PACKAGES, build_app.APP_PATHS, start="")
    with pytest.raises(SystemExit, match="sitecustomize"):
        build_app.runtime_from(package, tmp_path / "three" / "runtime")


def test_a_borrowed_runtime_can_renew_only_the_packages_that_moved(tmp_path, monkeypatch):
    """--renew: what the old version installed goes (its files, its library folder and its record), the
    pinned one is asked for without dependencies, and nothing else is touched or asked for; the
    import paths become the build's, so a folder of code the old version did not have is found."""
    package = tmp_path / "holobuilder-0.0.1.zip"
    site = "runtime/Lib/site-packages/"
    old = [p.replace("highspy==", "highspy==0") for p in build_app.PACKAGES]
    stale = next(p for p in old if p.startswith("highspy=="))
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("runtime/python.exe", "")
        zf.writestr(site + "sitecustomize.py", build_app.SITECUSTOMIZE)
        zf.writestr("runtime/python315._pth", "\n".join(["python315.zip", ".", *build_app.APP_PATHS[:-1]]))
        zf.writestr("runtime/python315.zip", "")
        for p in old:
            name, _, version = p.partition("==")
            info = f"{name}-{version}.dist-info"
            files = [f"{name}/__init__.py", f"{name}.libs/a,b.dll", f"{info}/METADATA", f"{info}/RECORD"]
            for f in files[:-1]:
                zf.writestr(site + f, p)
            rows = [f'"{f}",,' for f in files] + ["../../python.exe,,"]
            zf.writestr(site + files[-1], "\n".join(rows))
        zf.writestr(site + "unlisted/__init__.py", "kept")

    class Ran:
        stdout = build_app.PY_VERSION + "\n"

    asked = []

    def pip(folder, what):
        asked.append(what)
        assert not list(folder.glob("highspy*"))  # gone whole before the new one comes
        name, _, version = what[-1].partition("==")
        (folder / f"{name}-{version}.dist-info").mkdir()

    monkeypatch.setattr(build_app.subprocess, "run", lambda *a, **k: Ran())
    monkeypatch.setattr(build_app, "install_into", pip)
    with pytest.raises(SystemExit, match="highspy"):  # not asked to renew: the old refusal
        build_app.runtime_from(package, tmp_path / "one" / "runtime")
    assert asked == []
    dest = tmp_path / "two" / "runtime"
    build_app.runtime_from(package, dest, renew=True)
    assert asked == [["--no-deps", next(p for p in build_app.PACKAGES if p.startswith("highspy=="))]]
    assert (dest / "python315._pth").read_text("utf8").split("\n") == [
        "python315.zip",
        ".",
        "Lib\\site-packages",
        *build_app.APP_PATHS,
        "import site",
        "",
    ]
    assert (dest / "python.exe").is_file()  # a RECORD never reaches outside site-packages
    left = dest / "Lib" / "site-packages"
    assert (left / "unlisted" / "__init__.py").read_text("utf8") == "kept"
    others = [p for p in old if p != stale]
    assert all((left / p.partition("==")[0] / "__init__.py").read_text("utf8") == p for p in others)
    build_app.renew_packages(left)
    assert len(asked) == 1  # already the build's: nothing to download


def test_the_checks_run_on_the_zip_itself(tmp_path, monkeypatch):
    """Not on the folder it was packed from, and nothing is left behind."""
    package, seen = tmp_path / "holobuilder-0.0.1.zip", []
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("app/x.py", "packed")
    monkeypatch.setattr(build_app, "BUILD", tmp_path)
    (tmp_path / "checked").mkdir()
    (tmp_path / "checked" / "stale").write_text("x", "utf8")
    for name in ("check_package", "smoke"):
        monkeypatch.setattr(
            build_app,
            name,
            lambda folder, name=name: seen.append(
                (name, (folder / "app" / "x.py").read_text("utf8"), sorted(p.name for p in folder.iterdir()))
            ),
        )
    build_app.check_zip(package)
    assert seen == [("check_package", "packed", ["app"]), ("smoke", "packed", ["app"])]
    assert not (tmp_path / "checked").exists()


@needs_git
def test_only_committed_code_is_published(monkeypatch):
    listed = " M src/hbuilder/domain/song.py\0?? tools/app/new.py\0 M data/cards.json\0 M docs/x.md\0"

    class Ran:
        stdout = listed.encode()

    monkeypatch.setattr(build_app, "app_files", lambda: ["src/hbuilder/domain/song.py", "tools/app/new.py"])
    monkeypatch.setattr(build_app.subprocess, "run", lambda *a, **k: Ran())
    monkeypatch.setattr(build_app, "PRIVATE_SHIPPED", ("tools/refresh/absent.py",))
    assert build_app.not_released() == [
        "src/hbuilder/domain/song.py is not as committed",
        "tools/app/new.py is not as committed",
        "tools/refresh/absent.py is missing",
    ]


@needs_git
def test_the_packages_interpreter_finds_every_module_of_the_app(tmp_path, monkeypatch):
    """The app's code as the package holds it, imported by an interpreter that sees only the
    import paths the package's `._pth` lists (`APP_PATHS`) and the standard library: every
    module of the project that its code imports is found (the runtime's own packages are
    another check, on the built package)."""
    app = tmp_path / "app"
    for rel in build_app.app_files():
        if rel.endswith(".py") and (paths.REPO / rel).is_file():
            target = app / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(paths.REPO / rel, target)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    folders = [str((runtime / p.replace("\\", "/")).resolve()) for p in build_app.APP_PATHS]
    repo = str(paths.REPO.resolve()).lower()
    real = subprocess.run

    def isolated(cmd, **kw):
        # nothing of this checkout (an editable install), only the package's paths
        head = (
            "import sys; sys.path[:] = [p for p in sys.path if not p.lower().startswith(%r)]; "
            "sys.path[:0] = %r; " % (repo, folders)
        )
        return real([sys.executable, "-I", "-c", head + cmd[-1]], **kw)

    monkeypatch.setattr(build_app.subprocess, "run", isolated)
    ours = {p.stem for p in app.rglob("*.py")} | {p.name for p in app.rglob("*") if p.is_dir()}
    missing = build_app.missing_imports(tmp_path)
    assert {name: files for name, files in missing.items() if name in ours} == {}
