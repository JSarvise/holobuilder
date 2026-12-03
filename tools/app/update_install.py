"""Try a built package on this PC's real install, before it is published.

    python tools/app/update_install.py ZIP                  dry run: what it would do
    python tools/app/update_install.py ZIP --go             back the install up, then update it
    python tools/app/update_install.py --restore BACKUP     put a backup back

It does what the app's "Update now" does, with the installer's own pieces (its lock, `recover`, `swap`,
the entry in Windows' Apps) and without the server: nothing is published and version.json is not read.
Close the app first; it is refused while anything runs from the install.

ZIP is a package `build_app.py` built, with its record beside it (`release_record`): a file that is
not the recorded one is refused, and a successful `--go` on this PC's registered install notes in the
record that the package was tried (in any other `--dir` it does not). `build_app.py --publish` uploads
that same file, and only with that note. `--restore` takes the note back, and the install's data goes
back to the backup's too: what the app wrote since the trial is undone with it.

The backup is a whole copy of the install (its settings and account included) in `--backups`. The
installer exe beside app/ stays as it is: an update brings it to the release's own from the server.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))  # this checkout's hbuilder first
from hbuilder import paths  # noqa: E402

if str(paths.APP_DIR) not in sys.path:
    sys.path.insert(0, str(paths.APP_DIR))
import installer  # noqa: E402
import release_record  # noqa: E402

BUILD = paths.REPO / "build"
BACKUPS = paths.REPO.parent / "hb-release-backup"


def differences(folder: Path, package: Path) -> list[str]:
    """What the install has not got as the package holds it, the user's own data aside."""
    kept = tuple(installer.PRESERVE)
    wrong = []
    with zipfile.ZipFile(package) as zf:
        for info in zf.infolist():
            path = folder / info.filename
            if info.is_dir() or info.filename.startswith(kept):
                continue
            if not path.is_file() or path.read_bytes() != zf.read(info):
                wrong.append(info.filename)
    return wrong


def is_the_install(folder: Path) -> bool:
    """Whether `folder` is the one Windows' Apps names (the default one when it names none)."""
    real = installer.registered_dir() or installer.DEFAULT_DIR
    return os.path.normcase(os.path.abspath(folder)) == os.path.normcase(os.path.abspath(real))


def update(folder: Path, package: Path, go: bool, backups: Path) -> int:
    record = release_record.read(package)
    was = installer.installed_version(folder)
    backup = backups / f"install-{was}-{time.strftime('%Y%m%d-%H%M%S')}"
    print(f"install   {folder} ({was})")
    print(f"package   {package} ({record['version']}, commit {record['commit'][:10]})")
    print(f"kept      {', '.join(installer.user_data(folder))}")
    print(f"backup    {backup}")
    for problem in record["problems"]:
        print(f"note      it cannot be published as it is: {problem}")
    if not is_the_install(folder):
        print("note      this is not the PC's registered install: it will not count as the trial")
    if not go:
        print("dry run: nothing changed (add --go)")
        return 0
    try:
        with installer.only_one():
            installer.wait_closed(folder, 3)
            for note in installer.recover(folder):  # what an interrupted update had left
                print(f"note      {note}")
            kept = installer.user_data(folder)
            shutil.copytree(folder, backup)
            run = installer.new_run(folder)
            try:
                with zipfile.ZipFile(package) as zf:
                    zf.extractall(run / installer.UNPACKED)
                installer.rename(run / installer.UNPACKED, run / installer.NEW)
                installer.swap(folder, run)
            except Exception:
                if installer.untouched(run):
                    installer.retire(run)
                raise
            installer.retire(run)
    except installer.Stopped as exc:
        print(f"REFUSED   {exc}")
        if isinstance(exc, installer.Whose):
            print(
                f"          {installer.SETUP_NAME} asks it: open it, put the data back, then try this again"
            )
        return 2
    installer.register(folder, record["version"])

    wrong = [f"not as packaged: {name}" for name in differences(folder, package)]
    wrong += [f"lost: {rel}" for rel in kept if not (folder / rel).exists()]
    if wrong:
        print(*wrong[:20], sep="\n")
        print(f"FAILED    go back: python tools/app/update_install.py --restore {backup}")
        return 1
    if is_the_install(folder):
        release_record.mark_installed(package)
    print(f"UPDATED   to {record['version']}, every file as packaged. Open it and try it")
    print(f"go back   python tools/app/update_install.py --restore {backup}")
    return 0


def unmark(package: Path) -> None:
    """`package` no longer counts as tried."""
    try:
        release_record.mark_installed(package, False)
        print(f"note      {package.name} no longer counts as tried: install it again to publish it")
    except SystemExit:
        pass  # no such package here, or not the recorded one: nothing that could be published


def restore(folder: Path, backup: Path, build: Path) -> int:
    """The backup's app/ and runtime/ in place again, its data included: what the app wrote since the
    trial (a refresh, the pull history, an edited collection) goes with the version being undone. The
    backup is only read, and everything is copied before anything is moved, so this can be repeated
    whatever stopped it."""
    version = installer.installed_version(backup)
    if version is None:
        print(f"REFUSED   {backup} is no backup of an install")
        return 2
    undone = build / f"{installer.APP}-{installer.installed_version(folder)}.zip"
    aside = folder.parent / f".{installer.APP}-restore"
    try:
        with installer.only_one():
            installer.wait_closed(folder, 3)
            shutil.rmtree(aside, ignore_errors=True)  # copies of the backup, or the app being undone
            done: list[tuple[Path, Path]] = []
            for part in installer.PARTS:
                shutil.copytree(backup / part, aside / "new" / part)
            unmark(undone)  # before it changes: a restore cut short already counts
            try:
                for part in installer.PARTS:
                    if (folder / part).exists():
                        installer.rename(folder / part, aside / "old" / part)
                        done.append((folder / part, aside / "old" / part))
                for part in reversed(installer.PARTS):  # the runtime last: nothing opens until then
                    installer.rename(aside / "new" / part, folder / part)
                    done.append((aside / "new" / part, folder / part))
            except OSError as exc:
                for was, now in reversed(done):
                    installer.rename(now, was)
                raise installer.Stopped(f"{installer.IN_USE} ({exc})") from exc
    except installer.Stopped as exc:
        print(f"REFUSED   {exc}")
        return 2
    installer.register(folder, version)
    shutil.rmtree(aside, ignore_errors=True)
    print(f"RESTORED  {version}, with its data of then (the backup stays)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("package", nargs="?", type=Path, metavar="ZIP")
    ap.add_argument("--go", action="store_true", help="do it (default: say what it would do)")
    ap.add_argument("--restore", type=Path, default=None, metavar="BACKUP")
    ap.add_argument("--dir", type=Path, default=None, help="the install (default: the registered one)")
    ap.add_argument("--backups", type=Path, default=BACKUPS)
    ap.add_argument("--build", type=Path, default=BUILD, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if (args.package is None) == (args.restore is None):
        ap.error("name the package to try, or the backup to --restore")
    folder = args.dir or installer.registered_dir() or installer.DEFAULT_DIR
    if args.restore is not None:  # also when an earlier --restore was cut short with the app aside
        return restore(folder, args.restore, args.build)
    if not installer.has_app(folder):
        print(f"REFUSED   no holobuilder is installed in {folder}")
        return 2
    return update(folder, args.package, args.go, args.backups)


if __name__ == "__main__":
    raise SystemExit(main())
