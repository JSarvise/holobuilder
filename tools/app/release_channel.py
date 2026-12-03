"""The published version.json: keep it, change who must update, put an earlier one back.

    python tools/app/release_channel.py show                      what the apps are told now
    python tools/app/release_channel.py save                      keep the live file (here and there)
    python tools/app/release_channel.py require 0.3.0 [--go]      older apps must update to the latest
    python tools/app/release_channel.py restore FILE [--go]       offer a kept file's release again
    python tools/app/release_channel.py protect [--go]            the published release, installed by the
                                                                  exe in build/

Every installed app reads version.json when it starts and while it is open. `latest` is what it
offers, `min_version` the oldest one that may go on without updating: a release is optional while
`min_version` is the previous version, and mandatory once it is its own. `require` changes that
field alone and signs the file again (signing.py), so the package users download is the one already
published; giving it the previous version back makes the release optional again.

`require`, `restore` and `protect` say what they would do; `--go` does it. They keep the live file
first, and change it only if it is still the one they read. An app already updated stays as it is:
`restore` stops a rollout, and a user goes back only through a new version built from the good code.

Every file that goes out has the barrier (`barrier_problems`). The installers before SAFE_SETUP can
lose what the user has in an install: run again after an update that stopped half-way, they delete
the folder it was moved to. All of them compute the space they need from the file's `size`, before
they delete or move anything, and stop there when it is null; `setup_min` tells the ones that read it
to get the new installer. What is downloaded is in `package`, which only SAFE_SETUP and later read.
The fields an installed app reads (`latest`, `min_version`, `notes`, `setup_url`, `setup_sha256`) are
where they were. So `restore` never sends the old bytes: it signs a new file with that release's
package and the installer published now. `protect` gives both things to a release published without.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
import sys
import time
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))  # this checkout's hbuilder first
from hbuilder import paths  # noqa: E402

if str(paths.APP_DIR) not in sys.path:
    sys.path.insert(0, str(paths.APP_DIR))
import signing  # noqa: E402
import whats_new  # noqa: E402

# The first installer (installer.SETUP_VERSION) that keeps the user's data whatever stops it.
SAFE_SETUP = "1.0.1"
REMOTE = "/srv/holobuilder/app"
BACKUPS = paths.REPO.parent / "hb-release-backup"
Ssh = Callable[..., bytes]


def read(raw: bytes) -> dict:
    """version.json's fields, once its signature is the release key's."""
    meta = json.loads(raw)
    signing.verify(signing.canonical(meta), meta.get("sig", ""))
    return meta


def encode(meta: dict) -> bytes:
    return json.dumps(meta, indent=1).encode()


def barrier_problems(meta: dict) -> list[str]:
    """Why an installer before SAFE_SETUP would not stop at this file before it touches anything, or
    the ones from it on could not install from it."""
    package, found = meta.get("package"), []
    if "size" not in meta or meta["size"] is not None:
        found.append("size is not null")
    found += [f"{name} is outside package" for name in ("url", "sha256") if name in meta]
    if whats_new.version_key(str(meta.get("setup_min", ""))) < whats_new.version_key(SAFE_SETUP):
        found.append(f"setup_min is not {SAFE_SETUP} or later")
    if not isinstance(package, dict):
        return [*found, "there is no package"]
    if type(package.get("size")) is not int or package["size"] <= 0:
        found.append("the package's size is not a number of bytes")
    for what, of, name in (("package", package, "sha256"), ("installer", meta, "setup_sha256")):
        if not re.fullmatch("[0-9a-f]{64}", str(of.get(name))):
            found.append(f"the {what} has no sha256")
    for what, of, name in (("package", package, "url"), ("installer", meta, "setup_url")):
        if not isinstance(of.get(name), str) or not of[name]:
            found.append(f"the {what} has no url")
    return found


def with_barrier(meta: dict) -> dict:
    problems = barrier_problems(meta)
    if problems:
        raise SystemExit(
            "a version.json without the barrier that keeps old installers from losing data "
            f"({'; '.join(problems)}): nothing done. `release_channel.py protect` puts it in the live one"
        )
    return meta


def version_file(*, latest: str, min_version: str, notes: str, package: dict, setup: dict) -> bytes:
    """The one way a version.json is made: signed, with the barrier. `package`: url, sha256 and size of
    the zip; `setup`: setup_url, setup_sha256 and setup_size of the installer that puts it in."""
    meta = {
        "latest": latest,
        "min_version": min_version,
        "notes": notes,
        "size": None,  # the barrier
        "setup_min": SAFE_SETUP,
        "package": {name: package.get(name) for name in ("url", "sha256", "size")},
        # the app brings the exe beside it up to this one before it hands over (setup_exe.py)
        **{name: setup[name] for name in ("setup_url", "setup_sha256", "setup_size")},
        "published_at": int(time.time()),
    }
    with_barrier(meta)
    meta["sig"] = signing.sign(signing.canonical(meta))
    return encode(meta)


def again(raw: bytes, setup: dict) -> bytes:
    """The release the signed file `raw` names (with or without the barrier), installed by `setup`."""
    meta = read(raw)
    return version_file(
        latest=meta["latest"],
        min_version=meta["min_version"],
        notes=meta.get("notes", ""),
        package=meta.get("package") or meta,  # a file from before the barrier has them at the top
        setup=setup,
    )


def with_min_version(raw: bytes, oldest: str) -> bytes:
    """The signed file with `min_version` changed to `oldest` and nothing else."""
    meta = with_barrier(read(raw))
    key = whats_new.version_key(oldest)
    if not key or key > whats_new.version_key(meta["latest"]):
        raise SystemExit(f"{oldest!r} is no version up to the latest ({meta['latest']})")
    if oldest == meta["min_version"]:
        raise SystemExit(f"min_version is {oldest} already: nothing to change")
    new = {**meta, "min_version": oldest}
    new["sig"] = signing.sign(signing.canonical(new))
    out = encode(new)
    changed = {k for k in read(out) if new[k] != meta.get(k)}
    if changed != {"min_version", "sig"} or set(new) != set(meta):
        raise SystemExit(f"more than min_version would change ({', '.join(sorted(changed))}): nothing done")
    return out


def optional_min(raw: bytes, version: str, asked: str | None = None) -> str:
    """The `min_version` a new release comes out with: the live file's, so nobody who could go on
    without updating is suddenly asked to. `asked` may only be an older one, or the first one ever
    (`raw` empty: nothing published yet). Raising it is `require`, a decision of its own."""
    key = whats_new.version_key
    if not raw:
        oldest = asked or ""
        if not oldest:
            raise SystemExit("nothing is published yet: --min-version says the oldest app that may go on")
    else:
        live = read(raw)
        if key(live["latest"]) > key(version):
            raise SystemExit(f"the server already has {live['latest']}, newer than {version}")
        oldest = asked or live["min_version"]
        if key(oldest) > key(live["min_version"]):
            raise SystemExit(
                f"--min-version {oldest} would make apps from {live['min_version']} on update: a release "
                "comes out optional. Leave it out, and use release_channel.py require when that is decided"
            )
    if not key(oldest) or key(oldest) >= key(version):
        raise SystemExit(f"min_version {oldest!r} is not an earlier version than {version}")
    return oldest


def told(meta: dict) -> str:
    """What the file tells an app, in words."""
    if meta["min_version"] == meta["latest"]:
        who = "every older app must update"
    else:
        who = f"optional; only apps older than {meta['min_version']} must update"
    return f"latest {meta['latest']}: {who}"


class Channel:
    """The live file on the server, through the publisher's ssh."""

    def __init__(self, ssh: Ssh, target: str, backups: Path = BACKUPS) -> None:
        self.ssh, self.target, self.backups = ssh, target, backups

    def live(self) -> bytes:
        return self.ssh(self.target, f"cat {REMOTE}/version.json")

    def if_any(self) -> bytes:
        """The live file, or nothing when there is none (a server that does not answer still raises)."""
        return self.ssh(self.target, f"cat {REMOTE}/version.json 2>/dev/null || true")

    def save(self, raw: bytes) -> Path:
        """Keep `raw` beside the live file on the server and in `backups` here."""
        name = f"version-{read(raw)['latest']}-{time.strftime('%Y%m%d-%H%M%S')}.json"
        self.backups.mkdir(parents=True, exist_ok=True)
        kept = self.backups / name
        kept.write_bytes(raw)
        self.ssh(self.target, f"cat > {REMOTE}/{name}", data=raw)
        return kept

    def put(self, path: Path, name: str, sha256: str) -> str:
        """Upload `path` under a name of its own bytes, which no other file ever takes, and check it
        there. -> its route."""
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != sha256:
            raise SystemExit(f"{path} changed while it was being published: nothing was")
        name = f"{Path(name).stem}-{sha256[:12]}{Path(name).suffix}"
        tmp = f".{name}.{secrets.token_hex(6)}.tmp"
        self.ssh(
            self.target,
            f"cd {REMOTE} && cat > {tmp} && echo '{sha256}  {tmp}' | sha256sum -c --quiet - && mv {tmp} {name}",
            data=data,
        )
        return f"app/{name}"

    def has(self, package: dict) -> None:
        """The zip on the server is the one `package` describes: nobody is offered one that is not there."""
        if not re.fullmatch(r"app/[\w.-]+", package["url"]):
            raise SystemExit(f"{package['url']!r} is not a file of this server")
        name = package["url"].removeprefix("app/")
        self.ssh(
            self.target,
            f"cd {REMOTE} && echo '{package['sha256']}  {name}' | sha256sum -c --quiet - "
            f'&& test "$(wc -c < {name})" -eq {int(package["size"])}',
        )

    def put_setup(self, exe: Path, sha256: str) -> dict:
        """Upload an installer. -> what version.json says of it."""
        import installer  # noqa: PLC0415

        return {
            "setup_url": self.put(exe, f"{exe.stem}-{installer.SETUP_VERSION}{exe.suffix}", sha256),
            "setup_sha256": sha256,
            "setup_size": exe.stat().st_size,
        }

    def replace(self, was: bytes, new: bytes) -> None:
        """Publish `new` in one step, if the live file is still `was` (b"": there is none), and read it
        back. Nothing without the barrier goes out, wherever it comes from."""
        with_barrier(read(new))
        still = f"echo '{hashlib.sha256(was).hexdigest()}  version.json' | sha256sum -c --quiet -"
        tmp = f".version.json.{secrets.token_hex(6)}.tmp"
        self.ssh(
            self.target,
            f"cd {REMOTE} && cat > {tmp} && {still if was else 'test ! -e version.json'} && mv {tmp} version.json",
            data=new,
        )
        if self.live() != new:
            raise SystemExit("the live version.json is not the one just sent: look at the server")


def main(argv: list[str] | None = None, channel: Channel | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("action", choices=("show", "save", "require", "restore", "protect"))
    ap.add_argument("what", nargs="?", help="require: the oldest version that may go on; restore: the file")
    ap.add_argument("--go", action="store_true", help="do it (default: say what would change)")
    args = ap.parse_args(argv)
    if (args.action in ("require", "restore")) != (args.what is not None):
        ap.error("require needs a version and restore a file; the others need nothing")
    if channel is None:
        import publish  # noqa: PLC0415

        channel = Channel(publish.ssh, publish.ssh_target())
    was = channel.live()
    live = read(was)
    print("now:  ", told(live))
    for problem in barrier_problems(live):
        print("       no barrier against the old installers:", problem)
    if args.action == "save":
        print("kept: ", channel.save(was))
    if args.action in ("show", "save"):
        return 0
    exe, sha256 = None, ""
    if args.action == "protect":
        import build_app  # noqa: PLC0415

        exe = build_app.setup_exe_for_release()
        sha256 = hashlib.sha256(exe.read_bytes()).hexdigest()
        if not barrier_problems(live) and live["setup_sha256"] == sha256:
            print("it has the barrier and names that installer already: nothing to change")
            return 0
        print(f"then:  the same release, installed by {exe.name} {sha256[:12]}; older installers stop")
        new = b""  # once the installer it names is on the server
    elif args.action == "restore":
        new = again(Path(args.what).read_bytes(), with_barrier(live))
        print("then: ", told(read(new)))
    else:
        new = with_min_version(was, args.what)
        print("then: ", told(read(new)))
    if not args.go:
        print("nothing changed (add --go)")
        return 0
    if args.action != "require":  # the release it goes on offering, or offers again, can be downloaded
        channel.has(live.get("package") or live if exe is not None else read(new)["package"])
    if exe is not None:
        new = again(was, channel.put_setup(exe, sha256))
    kept = channel.save(was)
    channel.replace(was, new)
    print(f"published. To go back: python tools/app/release_channel.py restore {kept} --go")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
