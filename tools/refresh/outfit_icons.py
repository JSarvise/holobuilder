"""Extract each outfit's square icon to dumps/outfit_icons/img_cos_2d_thumb_<costume>.webp.

THE ASSET: the game's outfit selector draws, for every outfit of a holomem, the Octo-delivered
Texture2D `img_cos_2d_thumb_<costume>`: 512x512, transparent background, the holomem from the
eyes to the hips in that outfit. `<costume>` is the master's `Costume` field 5
(`00031-uniq-0105-00`), and it is the card id without its rarity segment
(`card-00031-5-uniq-0105-00`): each outfit's `Costume` field 4 names the leader skill of exactly
that card (`outfit_key`).

The bundles come from the game's own on-disk Octo cache (`octo_fetch.local_cache_index`, the md5
of each file checked against the production catalogue), header-XOR-decrypted from the asset
name (`octo_crypto`). Offline by default. `--fetch` sends the outfits the cache lacks to
`octo_fetch.fetch` (the Octo CDN, 1 request per second, md5-verified), as `card_art_sync.py`
does for card art.

The output only grows: an icon already written is kept, nothing is removed. An icon is decided
by its name alone, so one the game re-authors under the same name keeps its first extraction;
delete that file and the next run writes it again. An outfit whose bundle is not available is
listed and left unwritten; the pages fall back to the card's portrait for it. Without the game
install (or with HB_NO_GAME) the step reads no cache, lists every outfit still missing and exits
0: only a bundle that does not decode, or an icon that cannot be saved, fails it.

    python tools/refresh/outfit_icons.py            # what the local cache holds
    python tools/refresh/outfit_icons.py --status   # what is missing, write nothing
    python tools/refresh/outfit_icons.py --fetch    # also the CDN for the rest
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))  # this checkout's hbuilder first
from hbuilder import paths  # noqa: E402
from hbuilder.errors import MissingInput, run_cli  # noqa: E402

sys.path.insert(0, str(paths.REFRESH_DIR))
DUMPS = paths.DUMPS
OUT = DUMPS / "outfit_icons"
FETCHED = DUMPS / "octo_fetched"
FAMILY = "img_cos_2d_thumb_"
QUALITY = 82

_CARD_ID = re.compile(r"^card-([0-9]{5})-[0-9]-([a-z]+-[0-9]{4}-[0-9]{2})$")


def outfit_key(card_id: str) -> str | None:
    """'card-00031-5-uniq-0105-00' -> '00031-uniq-0105-00' (the card's outfit); None for an id
    of another shape."""
    m = _CARD_ID.match(card_id)
    return f"{m.group(1)}-{m.group(2)}" if m else None


def icon_name(card_id: str) -> str | None:
    key = outfit_key(card_id)
    return FAMILY + key if key else None


def catalogue_names() -> dict[str, str]:
    """{asset name: md5} of every outfit icon the decrypted catalogues in dumps/ list (the one
    shipped in the build, then the production one, which wins). Reads only those files: no game
    install needed."""
    from master_db import decode_record  # noqa: PLC0415

    out: dict[str, str] = {}
    for fn in ("octocacheevai.dec", "octocacheevai_prod.dec"):
        path = DUMPS / fn
        if not path.is_file():
            continue
        top = decode_record(path.read_bytes())
        for blob in list(top.get(2, [])) + list(top.get(3, [])):
            rec = decode_record(blob)
            md5, name = rec.get(5, [None])[0], rec.get(2, [None])[0]
            if md5 and name and name.decode().startswith(FAMILY):
                out[name.decode()] = md5.decode()
    return out


def game_cache_readable() -> bool:
    try:
        return os.path.isdir(paths.octo_cache())
    except MissingInput:
        return False


def _texture(body: bytes, name: str):
    import UnityPy  # noqa: PLC0415

    UnityPy.config.FALLBACK_UNITY_VERSION = "6000.3.15f1"
    import octo_crypto  # noqa: PLC0415

    env = UnityPy.load(io.BytesIO(octo_crypto.decrypt_bundle(body, name)))
    best = None
    for obj in env.objects:
        if obj.type.name != "Texture2D":
            continue
        image = obj.read().image
        if image and (best is None or image.width * image.height > best.width * best.height):
            best = image
    return best


def _fetched(name: str, md5: str) -> bytes | None:
    """The copy in dumps/octo_fetched when its md5 is the catalogue's (a stale or partial file
    is passed over)."""
    path = FETCHED / (name + ".bundle")
    if not path.is_file():
        return None
    body = path.read_bytes()
    return body if hashlib.md5(body).hexdigest() == md5 else None


def _bundle(name: str, md5: str, local: dict) -> bytes | None:
    """The bundle's bytes whose md5 is the catalogue's: from dumps/octo_fetched, else from the
    game's cache."""
    import octo_fetch  # noqa: PLC0415

    return _fetched(name, md5) or octo_fetch._from_local(local, md5)


def _save(image, dst: Path) -> None:
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    try:
        # the default encoder effort: method 6 takes ~60x longer (~4 s an icon) for 2-3 % fewer bytes
        image.convert("RGBA").save(tmp, "WEBP", quality=QUALITY)
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)


def build(
    *, fetch: bool = False, status: bool = False, names: dict[str, str] | None = None
) -> tuple[int, int, list[tuple[str, str]]]:
    """(written, already on disk, [(name, why not)]). `names`: the catalogue's icons, read when
    not given."""
    import octo_fetch  # noqa: PLC0415

    names = catalogue_names() if names is None else names
    todo = {n: m for n, m in sorted(names.items()) if not (OUT / (n + ".webp")).is_file()}
    have = len(names) - len(todo)
    if status or not todo:
        return 0, have, [(n, "not written") for n in todo]
    local = octo_fetch.local_cache_index()
    absent = [n for n, m in todo.items() if m not in local and _fetched(n, m) is None]
    if fetch and absent:
        octo_fetch.fetch(absent)
    OUT.mkdir(parents=True, exist_ok=True)
    written, misses = 0, []
    for name, md5 in todo.items():
        body = _bundle(name, md5, local)
        if body is None:
            misses.append((name, "not in the game's cache" + ("" if fetch else " (--fetch asks the CDN)")))
            continue
        try:
            image = _texture(body, name)
        except Exception as exc:  # noqa: BLE001 -- one bad bundle must not stop the others
            misses.append((name, f"unreadable: {type(exc).__name__}"))
            continue
        if image is None:
            misses.append((name, "no Texture2D"))
            continue
        try:
            _save(image, OUT / (name + ".webp"))
        except OSError as exc:  # a full disk, a locked file: the others still get their turn
            misses.append((name, f"not saved: {type(exc).__name__}"))
            continue
        written += 1
    return written, have, misses


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--fetch", action="store_true", help="ask the Octo CDN for what the game's cache lacks")
    ap.add_argument("--status", action="store_true", help="list what is missing; write nothing")
    args = ap.parse_args()
    names = catalogue_names()
    if not names:
        # not "up to date": nothing was checked
        print(
            f"no outfit icon checked: no decrypted catalogue in {DUMPS} lists any {FAMILY}* (the catalog step writes it)"
        )
        return 0
    if not args.status and not game_cache_readable():
        print(
            "no game install (or HB_NO_GAME): its cache is not read, so only dumps/octo_fetched can supply icons"
        )
    written, have, misses = build(fetch=args.fetch, status=args.status, names=names)
    print(f"{written} outfit icon(s) written, {have} already there -> {OUT}")
    for name, why in misses:
        print(f"  MISS {name}: {why}")
    # an outfit the game has not shown yet is normal; a bundle that does not decode, or an icon
    # that cannot be saved, fails the (soft) step
    return 1 if any(why.startswith(("unreadable", "no Texture2D", "not saved")) for _, why in misses) else 0


if __name__ == "__main__":
    run_cli(main)
