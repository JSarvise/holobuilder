"""What a built package is, written beside it: `build/holobuilder-X.Y.Z.json` for the .zip.

`build_app.py` writes it once the package has passed its own checks: the SHA-256 of the zip, the
commit and the kernels it was built from, the installer built from the same sources, the notes it
carries, and whatever stands in the way of publishing it. `update_install.py` reads it before it
puts the package on a real install, and notes that it did. `build_app.py --publish` reads it again
and uploads that file and no other.

The package is always the file the record names: `read` refuses a zip whose bytes are not the ones
recorded, so a package built again, copied badly or edited has no record.
"""

from __future__ import annotations

import hashlib
import json
import time
import zipfile
from pathlib import Path

KERNELS = "app/tools/web/kernel/prebuilt/kernels.json"  # cbuild's manifest, inside the package
CHANGELOG = "app/CHANGELOG.md"
VERSION = "app/tools/app/VERSION"


def path_for(package: Path) -> Path:
    return package.with_suffix(".json")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def inside(package: Path, name: str) -> str:
    """A text file of the package."""
    with zipfile.ZipFile(package) as zf:
        return zf.read(name).decode("utf-8")


def kernels(package: Path) -> dict[str, dict[str, str]]:
    """{library: the hash of its file and of the sources it was compiled from}, as packaged."""
    libraries = json.loads(inside(package, KERNELS))["libraries"]
    return {name: {"sha256": e["sha256"], "sources": e["sources"]} for name, e in libraries.items()}


def _write(package: Path, record: dict) -> None:
    tmp = path_for(package).with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, indent=1) + "\n", "utf-8")
    tmp.replace(path_for(package))


def write(package: Path, *, commit: str, setup_sha256: str | None, notes: str, problems: list[str]) -> dict:
    """The record of a package just built. `problems`: what keeps it from being published."""
    record = {
        "package": package.name,
        "version": inside(package, VERSION).strip(),
        "sha256": sha256(package),
        "size": package.stat().st_size,
        "commit": commit,
        "kernels": kernels(package),
        "setup_sha256": setup_sha256,
        "notes": notes,
        "problems": problems,
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "installed_at": None,  # `mark_installed`
    }
    _write(package, record)
    return record


def read(package: Path) -> dict:
    """The record of `package`, once the zip is byte for byte the one it describes."""
    if not package.is_file():
        raise SystemExit(f"there is no package {package}")
    try:
        record = json.loads(path_for(package).read_text("utf-8"))
        recorded = record["sha256"], record["version"]
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit(
            f"{path_for(package)} is missing or unreadable: build_app.py writes it when the package "
            "passes its checks; build it again"
        ) from None
    if sha256(package) != recorded[0]:
        raise SystemExit(f"{package} is not the file that was built: its SHA-256 is not the recorded one")
    if inside(package, VERSION).strip() != recorded[1]:
        raise SystemExit(f"{package} says another version than its record ({recorded[1]})")
    return record


def tried(package: Path) -> str | None:
    """When `package` was put on a real install; None when it was not, or is not the recorded file."""
    try:
        return read(package).get("installed_at")
    except SystemExit:
        return None


def mark_installed(package: Path, installed: bool = True) -> None:
    """Note that `package` is on a real install (or, taken off it, no longer is)."""
    record = read(package)
    record["installed_at"] = time.strftime("%Y-%m-%d %H:%M:%S") if installed else None
    _write(package, record)
