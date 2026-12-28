"""Publish the app's shared content from this PC to api.holobuilder.dev.

    python tools/app/publish.py            # hash, upload what is new, swap
    python tools/app/publish.py --dry-run  # say what it would do, send nothing

The store on the VPS is content-addressed, so a publish only ever ADDS files and the switch to
the new version is one rename:

    /srv/holobuilder/content/objects/<sha[:2]>/<sha>   every file, named by its sha256
    /srv/holobuilder/content/manifests/<id>.json       every manifest ever published
    /srv/holobuilder/content/manifest.json             the current one (written last)

Caddy serves them under /content/ behind the bearer token; objects are immutable, so the app
and the browser can cache them forever. An app that is half-way through a sync keeps reading
the objects its manifest names: nothing it needs is ever overwritten or removed by a publish.

The manifest lists, per repo-relative path: sha256, size and kind ('sync' = downloaded before
the app runs, 'lazy' = fetched when a page asks). What goes in is `content_spec.py`.

Transport: the publisher's SSH key (the same one the tracker deploy uses), a tar stream into
`tar -x` on the VPS -- no rsync on Windows, no server code. Hashes are cached by
(size, mtime) in dumps/.publish_hashes.json, so a re-publish rehashes only what changed.

Two files hold the game's data next to the publisher's own (`_ACCOUNT_PARTS`): what goes up is a
copy without it, made on the way. The files on this PC are only read.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))  # this checkout's hbuilder first
from hbuilder import paths  # noqa: E402
from hbuilder.domain.catalogue import (  # noqa: E402
    extension,
    ladder_gap,
    read_cards_document,
    read_ladder_document,
    valid_ladder,
)
from hbuilder.domain.collection import skill_ladder_from_mapping  # noqa: E402
from hbuilder.domain.loader import card_provenance_of, load_cards  # noqa: E402
from hbuilder.domain.schema import SchemaError  # noqa: E402
from hbuilder.domain.song_chart import SongError, load_charts  # noqa: E402

HERE = paths.APP_DIR
REPO = paths.REPO
sys.path.insert(0, str(paths.REFRESH_DIR))
from catalogue_floor import vocabulary  # noqa: E402

sys.path.insert(0, str(HERE))
import content_spec  # noqa: E402
import release_channel  # noqa: E402

REMOTE = "/srv/holobuilder/content"
HASH_CACHE = paths.DUMPS / ".publish_hashes.json"
REMOTE_CONF = paths.STATE / "tracker_remote.json"  # {"ssh": "root@<vps>", ...}
MANIFEST_VERSION = 1


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _tree_without_boards(tree: dict) -> bool:
    return bool([tree.pop(key) for key in ("unlocked", "placed") if key in tree])


def _cards_without_stats(cards: list) -> bool:
    """Null, as a card the publisher does not own already has it: the shape stays the same."""
    held = [card for card in cards if card.get("stats") is not None]
    for card in held:
        card["stats"] = None
    return bool(held)


# {file: what takes the publisher's account out of its document, saying whether there was any}
_ACCOUNT_PARTS = {
    f"{paths.DUMPS_REL}/skilltree.json": _tree_without_boards,
    f"{paths.DUMPS_REL}/cards_enriched.json": _cards_without_stats,
}


def published_bytes(repo: Path, rel: str) -> bytes:
    """What is published of one of `_ACCOUNT_PARTS`: the file as it is when it holds nothing of an
    account, else the same document without it. The tree is written as build_skilltree.py writes
    it, so a cleaned file and a rebuilt one are the same object."""
    raw = (repo / rel).read_bytes()
    doc = json.loads(raw)
    if not _ACCOUNT_PARTS[rel](doc):
        return raw
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()


def build_manifest(repo: Path, cache: dict, *, now: float | None = None) -> dict:
    """The manifest for what `content_spec` selects under `repo` (updates `cache` in place)."""
    files = {}
    for rel, kind, path in content_spec.iter_content(repo):
        if rel in _ACCOUNT_PARTS:
            # never from the cache: it may hold the hash of the file as it is on this PC
            cache.pop(rel, None)
            blob = published_bytes(repo, rel)
            files[rel] = {"sha256": hashlib.sha256(blob).hexdigest(), "size": len(blob), "kind": kind}
            continue
        st = path.stat()
        key = [st.st_size, st.st_mtime_ns]
        hit = cache.get(rel)
        sha = hit["sha256"] if hit and hit.get("key") == key else sha256_file(path)
        cache[rel] = {"key": key, "sha256": sha}
        files[rel] = {"sha256": sha, "size": st.st_size, "kind": kind}
    now = time.time() if now is None else now
    return {
        "version": MANIFEST_VERSION,
        "id": time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now)),
        "created_at": int(now),
        "files": files,
    }


def summary(manifest: dict) -> dict:
    out = {}
    for f in manifest["files"].values():
        k = out.setdefault(f["kind"], {"files": 0, "bytes": 0})
        k["files"] += 1
        k["bytes"] += f["size"]
    return out


def missing_objects(manifest: dict, remote: set[str]) -> dict[str, str]:
    """{sha: repo-relative path} for every object the VPS does not hold yet (one path per sha)."""
    out: dict[str, str] = {}
    for rel, f in manifest["files"].items():
        if f["sha256"] not in remote and f["sha256"] not in out:
            out[f["sha256"]] = rel
    return out


def object_name(sha: str) -> str:
    return f"objects/{sha[:2]}/{sha}"


def write_tar(stream, repo: Path, todo: dict[str, str], progress=None) -> None:
    """Every missing object into an uncompressed tar on `stream`, named objects/<aa>/<sha>.

    Uncompressed: most bytes are webp/png/moc3 that do not shrink, and gzip would make the
    upload CPU-bound on a fast line."""
    with tarfile.open(fileobj=stream, mode="w|") as tar:
        for i, (sha, rel) in enumerate(sorted(todo.items(), key=lambda kv: kv[1])):
            path = repo / rel
            blob = published_bytes(repo, rel) if rel in _ACCOUNT_PARTS else None
            if blob is not None and hashlib.sha256(blob).hexdigest() != sha:
                raise ValueError(f"{rel}: changed since the manifest was made")
            info = tarfile.TarInfo(object_name(sha))
            info.size = path.stat().st_size if blob is None else len(blob)
            info.mtime = int(time.time())
            info.mode = 0o644
            with open(path, "rb") if blob is None else io.BytesIO(blob) as f:
                tar.addfile(info, f)
            if progress:
                progress(i + 1, len(todo), info.size)


# ------------------------------------------------------------------ remote side (ssh)


def ssh_target() -> str:
    env = os.environ.get("HB_PUBLISH_SSH")
    if env:
        return env
    return json.loads(REMOTE_CONF.read_text("utf8"))["ssh"]


def ssh(target: str, command: str, *, data: bytes | None = None) -> bytes:
    r = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", target, command], input=data, capture_output=True, check=False
    )
    if r.returncode != 0:
        raise RuntimeError(
            f"ssh {command!r} failed ({r.returncode}): {r.stderr.decode(errors='replace').strip()}"
        )
    return r.stdout


def remote_objects(target: str) -> set[str]:
    out = ssh(
        target,
        f"mkdir -p {REMOTE}/objects {REMOTE}/manifests && find {REMOTE}/objects -type f -printf '%f\\n'",
    )
    return {line.strip() for line in out.decode().splitlines() if len(line.strip()) == 64}


def upload(target: str, repo: Path, todo: dict[str, str]) -> None:
    total = sum(
        len(published_bytes(repo, rel)) if rel in _ACCOUNT_PARTS else (repo / rel).stat().st_size
        for rel in todo.values()
    )
    sent = [0]
    t0 = time.time()

    def progress(i: int, n: int, size: int) -> None:
        sent[0] += size
        if i == n or i % 200 == 0:
            rate = sent[0] / max(time.time() - t0, 1e-3) / 1e6
            print(f"  {i}/{n} files  {sent[0] / 1e6:.0f}/{total / 1e6:.0f} MB  {rate:.1f} MB/s", flush=True)

    proc = subprocess.Popen(
        ["ssh", "-o", "BatchMode=yes", target, f"cd {REMOTE} && tar -xf - && echo extracted"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        write_tar(proc.stdin, repo, todo, progress)
    finally:
        proc.stdin.close()
    out, err = proc.communicate()
    if proc.returncode != 0 or b"extracted" not in out:
        raise RuntimeError(f"upload failed ({proc.returncode}): {err.decode(errors='replace')}")


def swap_manifest(target: str, manifest: dict) -> None:
    body = json.dumps(manifest, separators=(",", ":"), sort_keys=True).encode()
    mid = manifest["id"]
    import signing  # noqa: PLC0415 -- the publisher's private key (state/, never in git)

    ssh(target, f"cd {REMOTE} && cat > .manifest.sig.tmp", data=signing.sign(body).encode())
    ssh(
        target,
        f"cd {REMOTE} && cat > manifests/{mid}.json && "
        f"cp manifests/{mid}.json .manifest.json.tmp && mv .manifest.sig.tmp manifest.sig && "
        f"mv .manifest.json.tmp manifest.json",
        data=body,
    )


def write_client_version() -> None:
    """dumps/client_version.json from this PC's game install, for the app's login (it has no
    install to read). Left as it is when the install cannot be read: never a guess."""
    sys.path.insert(0, str(paths.REFRESH_DIR))
    import account_snapshot  # noqa: PLC0415 -- recon-side, only on the publisher
    import atomic_io  # noqa: PLC0415

    v = account_snapshot.app_version()
    if v:
        atomic_io.write_text(
            account_snapshot.CLIENT_VERSION_FILE,
            json.dumps({"version": v, "source": "publisher's install"}),
            "utf8",
        )
        print(f"game client version {v}")
    else:
        print("game client version: install not readable, client_version.json left as it is")


def check_catalogue_floor(repo: Path, version: str) -> None:
    """Check all records before publishing and the two base files against the signed minimum."""
    floor = vocabulary(version)
    cards = repo / "data/cards.json"
    ladder = repo / paths.DUMPS_REL / "skill_ladder.json"
    for path in (extension(cards), extension(ladder)):
        if not path.is_file():
            raise ValueError(f"{path.name} is required for sync, including when empty")
    read_cards_document(cards, strict=True)
    full_ladder = read_ladder_document(ladder, strict=True)
    if full_ladder is None:
        raise ValueError(f"{ladder.name} is missing")
    valid_ladder(full_ladder, strict=True)
    for card_path, ladder_path in ((cards, ladder), (extension(cards), extension(ladder))):
        load_cards(card_path, strict=True, include_next=False)
        card_provenance_of(card_path)
        records = json.loads(card_path.read_bytes())["cards"]
        levels = json.loads(ladder_path.read_bytes())
        skill_ladder_from_mapping(levels)
        if card_path == cards:
            for record in records:
                if problem := floor.card_problem(record):
                    raise ValueError(f"{cards.name}, {record['id']}: {problem} exceeds floor {version}")
            for cid, kinds in levels["cards"].items():
                if problem := floor.ladder_problem(kinds):
                    raise ValueError(f"{ladder.name}, {cid}: {problem} exceeds floor {version}")
            if orphans := levels["cards"].keys() - {record["id"] for record in records}:
                raise ValueError(f"{ladder.name}: no base card for {', '.join(sorted(orphans))}")
        for record in records:
            if gap := ladder_gap(record, levels["cards"].get(record["id"])):
                raise ValueError(f"{ladder_path.name}, {record['id']}: {gap}")
    for name in ("charts.json", "charts_all.json"):
        try:
            load_charts(ladder.with_name(name))
        except SongError as exc:
            raise ValueError(f"{name}: {exc}") from exc


# Run the published readers in isolation so their imports resolve to that release.
_RELEASE_READERS = """import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1] + '/src')
from hbuilder.domain.loader import load_cards, card_provenance_of
from hbuilder.domain.collection import skill_ladder_from_mapping, stat_basis_from_mapping, caps_by_rarity_from_mapping
from hbuilder.domain.song_chart import load_charts
cards, dumps = map(Path, sys.argv[2:])
load_cards(cards)
card_provenance_of(cards)
skill_ladder_from_mapping(json.loads((dumps / 'skill_ladder.json').read_bytes()))
for name in ('charts.json', 'charts_all.json'):
    load_charts(dumps / name)
for name, reader in [('card_caps.json', caps_by_rarity_from_mapping), ('card_level_curve.json', stat_basis_from_mapping)]:
    path = dumps / name
    if path.exists():
        reader(json.loads(path.read_bytes()))
"""


def check_release_readers(repo: Path, version: str) -> None:
    revision = {"0.3.0": "2885ac39", "0.3.1": "0d42a8a9"}.get(version)
    if revision is None:
        return
    with tempfile.TemporaryDirectory() as work:
        archive = Path(work) / "release.zip"
        commands = (
            [
                "git",
                "-C",
                str(paths.REPO),
                "archive",
                "--format=zip",
                "-o",
                str(archive),
                revision,
                "src/hbuilder",
            ],
            [
                sys.executable,
                "-IBS",
                "-c",
                _RELEASE_READERS,
                str(archive),
                str(repo / "data/cards.json"),
                str(repo / paths.DUMPS_REL),
            ],
        )
        for command in commands:
            result = subprocess.run(command, capture_output=True, text=True, errors="replace")
            if result.returncode:
                raise ValueError(f"release {version} compatibility check failed: {result.stderr.strip()}")


_REQUIRED_FILES = (
    "data/cards.json",
    "data/cards_next.json",
    f"{paths.DUMPS_REL}/skill_ladder.json",
    f"{paths.DUMPS_REL}/skill_ladder_next.json",
)
_CHECKED_FILES = (
    *_REQUIRED_FILES,
    *(
        f"{paths.DUMPS_REL}/{name}"
        for name in ("charts.json", "charts_all.json", "card_caps.json", "card_level_curve.json")
    ),
)


def check_no_account_goes_up(repo: Path, manifest: dict) -> None:
    """The last look at what every app would receive: the objects the manifest names for the board
    tree and the cards hold nothing of the publisher's account. It names the fields itself instead
    of asking `_ACCOUNT_PARTS`, so a cleaner that misses one is caught."""
    for rel in _ACCOUNT_PARTS:
        if not (entry := manifest["files"].get(rel)):
            continue
        blob = published_bytes(repo, rel)
        if hashlib.sha256(blob).hexdigest() != entry["sha256"]:
            raise ValueError(f"{rel}: missing or changed sync entry in manifest")
        doc = json.loads(blob)
        found = [key for key in ("unlocked", "placed") if key in doc]
        if isinstance(doc, list) and any(card.get("stats") is not None for card in doc):
            found = ["stats"]
        if found:
            raise ValueError(f"{rel} would publish the account's {', '.join(found)}")


def check_manifest_inputs(repo: Path, manifest: dict) -> None:
    check_no_account_goes_up(repo, manifest)
    for rel in _CHECKED_FILES:
        path = repo / rel
        entry = manifest["files"].get(rel)
        if not path.exists() and entry is None and rel not in _REQUIRED_FILES:
            continue
        if not path.is_file() or not entry or entry["kind"] != "sync" or sha256_file(path) != entry["sha256"]:
            raise ValueError(f"{rel}: missing or changed sync entry in manifest")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="hash and compare; send nothing")
    args = ap.parse_args(argv)

    target = ssh_target()
    channel = release_channel.Channel(ssh, target)
    min_version = release_channel.read(channel.live())["min_version"]
    try:
        check_catalogue_floor(REPO, min_version)
    except (OSError, SchemaError, ValueError) as exc:
        print(f"Catalogue rejected for {min_version}: {exc}", file=sys.stderr)
        return 1
    print(f"Catalogue checked for {min_version}")
    write_client_version()
    cache = json.loads(HASH_CACHE.read_text("utf8")) if HASH_CACHE.is_file() else {}
    t0 = time.time()
    try:
        manifest = build_manifest(REPO, cache)
        check_manifest_inputs(REPO, manifest)
        check_release_readers(REPO, min_version)
    except (OSError, ValueError) as exc:
        print(f"Content rejected for {min_version}: {exc}", file=sys.stderr)
        return 1
    HASH_CACHE.write_text(json.dumps(cache), "utf8")
    for kind, s in sorted(summary(manifest).items()):
        print(f"{kind:5s} {s['files']:6d} files  {s['bytes'] / 1e6:8.1f} MB")
    print(f"hashed in {time.time() - t0:.1f} s on {socket.gethostname()}")

    todo = missing_objects(manifest, remote_objects(target))
    new_bytes = sum(manifest["files"][rel]["size"] for rel in todo.values())
    print(f"new on the server: {len(todo)} objects, {new_bytes / 1e6:.1f} MB")
    if args.dry_run:
        print("dry run: nothing sent")
        return 0
    if todo:
        upload(target, REPO, todo)
        still = missing_objects(manifest, remote_objects(target))
        if still:
            print(
                f"ERROR: {len(still)} objects still missing after the upload; manifest NOT switched",
                file=sys.stderr,
            )
            return 1
    # The release channel or a local refresh can change during an upload.
    current_min = release_channel.read(channel.live())["min_version"]
    check_manifest_inputs(REPO, manifest)
    check_catalogue_floor(REPO, current_min)
    if current_min != min_version:
        check_release_readers(REPO, current_min)
    swap_manifest(target, manifest)
    print(f"published manifest {manifest['id']} ({len(manifest['files'])} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
