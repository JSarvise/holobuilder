"""An install and an update run by the installer's own code (`installer.Api._run`) against a local
release server, with tiny packages: what a person made survives, and nothing of the old code does.
The whole packages go through the same steps in `rehearse_update.py`."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import installer
import pytest
import rehearse_update as ru

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the installer is Windows only")


def package(folder: Path, version: str, *, code: dict[str, str]) -> Path:
    files = {
        "app/tools/app/launcher.py": "",
        "app/tools/app/VERSION": version,
        "app/tools/app/ui/app.ico": "",
        "app/data/cards.json": version,
        "runtime/pythonw.exe": version,
        **code,
    }
    path = folder / f"holobuilder-{version}.zip"
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return path


@pytest.fixture
def packages(tmp_path):
    old = package(tmp_path, "0.2.23", code={"app/tools/web/kernel/connect.dll": "old", "app/src/gone.py": ""})
    new = package(tmp_path, "0.3.0", code={"app/tools/web/kernel/prebuilt/connect.dll": "new"})
    return old, new


def test_an_update_keeps_the_users_files_and_only_the_new_code(tmp_path, packages):
    old, new = packages
    folder = tmp_path / "app folder"
    with ru.rehearsal_server(tmp_path) as server:
        server.release(old, "0.2.23", "0.2.22")
        ru.run_installer("install", folder)
        assert installer.installed_version(folder) == "0.2.23"
        ru.put_user_data(folder / "app", None)
        for rel in ("state/collection.json", "data/owned.json", "tools/recon/proxy/dumps/board_state.json"):
            path = folder / "app" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"mine: {rel}", "utf8")
        before = ru.user_files(folder)
        assert len(before) >= 8 and "app/state/app_settings.json" in before

        server.release(new, "0.3.0", "0.2.23")
        events = ru.run_installer("update", folder)
        assert {"keep", "switch", "shortcuts"} <= {e["step"] for e in events}
        assert ru.user_files(folder) == before
        assert installer.installed_version(folder) == "0.3.0"
        with zipfile.ZipFile(new) as zf:
            assert ru.code_files(folder) == set(zf.namelist())
        assert (tmp_path / "shortcuts" / "holobuilder.lnk").is_file()  # never the desktop


def test_the_rehearsals_interrupted_updates_leave_the_install_as_it_was(tmp_path, packages, monkeypatch):
    """What the rehearsal does to a real package, on a tiny one."""
    old, new = packages
    folder = tmp_path / "app"
    monkeypatch.setattr(installer, "RENAME_WAIT_S", 0.05)  # an antivirus lets go of a new file in a moment
    with ru.rehearsal_server(tmp_path) as server:
        server.release(old, "0.2.23", "0.2.22")
        ru.run_installer("install", folder)
        ru.put_user_data(folder / "app", None)
        before = ru.user_files(folder)
        server.release(new, "0.3.0", "0.2.23")
        ru.interrupted(folder)
        assert ru.user_files(folder) == before and installer.installed_version(folder) == "0.2.23"
        ru.run_installer("update", folder)
        assert ru.user_files(folder) == before and installer.installed_version(folder) == "0.3.0"


def test_the_rehearsal_takes_this_installer_as_the_one_of_the_previous_release(tmp_path, packages):
    """It reads a release published with the barrier, and a file in use leaves the install as it was."""
    old, new = packages
    folder, modules = tmp_path / "app folder", tmp_path / "old-installer"
    modules.mkdir()
    for name in ru.OLD_MODULES:
        (modules / name).write_bytes((Path(installer.__file__).parent / name).read_bytes())
    assert ru.is_safe(modules)
    with ru.rehearsal_server(tmp_path) as server:
        server.release(old, "0.2.23", "0.2.22")
        (said,) = ru.run_old_installer(modules, server, "install", folder)
        assert said["step"] == "done" and installer.installed_version(folder) == "0.2.23"
        ru.put_user_data(folder / "app", None)
        server.release(new, "0.3.0", "0.2.23")
        ru.stopped_by_its_own_installer(folder, modules, server)
        assert installer.installed_version(folder) == "0.2.23"


def test_a_package_that_is_not_the_signed_one_changes_nothing(tmp_path, packages):
    old, new = packages
    folder = tmp_path / "app"
    with ru.rehearsal_server(tmp_path) as server:
        server.release(old, "0.2.23", "0.2.22")
        ru.run_installer("install", folder)
        before = sorted(p.read_bytes() for p in folder.rglob("*") if p.is_file())
        server.release(new, "0.3.0", "0.2.23")
        server.files[f"app/{new.name}"] += b"x"
        with pytest.raises(ru.Failed, match="sha256"):
            ru.run_installer("update", folder)
        server.files["app/version.json"] = server.files["app/version.json"].replace(b"0.2.23", b"0.2.99")
        with pytest.raises(ru.Failed, match="signature"):
            ru.run_installer("update", folder)
        assert sorted(p.read_bytes() for p in folder.rglob("*") if p.is_file()) == before


def test_the_rehearsal_leaves_this_process_as_it_was(tmp_path, monkeypatch):
    import os

    import signing

    monkeypatch.setenv("HB_SETUP_TOKEN", "mine")

    def now():
        return signing.PRIVATE, signing.RELEASE_PUBKEY, installer.SERVER_URL, installer.LOCK, dict(os.environ)

    was = now()
    with ru.rehearsal_server(tmp_path):
        assert signing.RELEASE_PUBKEY != was[1] and os.environ["HB_SETUP_NO_REGISTRY"] == "1"
    assert now() == was


def test_it_never_works_on_the_real_install(tmp_path, capsys):
    with pytest.raises(SystemExit):
        ru.main(["--from", "a", "--to", "b", "--work", str(installer.DEFAULT_DIR / "x")])
    (tmp_path / "theirs.txt").write_text("x")
    with pytest.raises(SystemExit):
        ru.main(["--from", "a", "--to", "b", "--work", str(tmp_path)])
    assert (tmp_path / "theirs.txt").is_file()
    capsys.readouterr()
