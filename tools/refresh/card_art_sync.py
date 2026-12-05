"""Art for catalogued cards that the web/explorer art dir lacks.

For every card id without `tools/explorer/cards_explorer_art/<id>.webp` (portrait,
the game's roster image `img_card_vert_*`) or `<id>.sq.webp` (square,
`img_card_thumb_*`), fetch the two bundles from the Octo CDN by name
(`octo_fetch.fetch`: production catalogue, md5-verified, 1 req/s, cached under
dumps/octo_fetched), decrypt the 256-byte name-derived header (`octo_crypto`),
take the largest Texture2D and write the WEBP the page serves — the same
encode `build_explorer.export_art` uses (quality 80). The native PNG is kept
under dumps/card_art/<family>/<WxH>/ so a later full `export_art` finds it. For
these cards, also save the full landscape in dumps/card_images when Octo lists it.

Why not `build_explorer.export_art`: it PURGES the art dir of anything it cannot
source from dumps/card_art natives, and on a machine whose dumps/ were lost that
is 340 committed files. This adds and never removes.

Why not `card_images.py --from-cache`: that reads the game's own on-disk Octo
cache, which only holds what the game has already shown the player. A card the
game just shipped may not be there yet; the CDN has it.

    python card_art_sync.py            # fetch + render what is missing
    python card_art_sync.py --status   # list what is missing, no network
"""

from __future__ import annotations

import io
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))  # this checkout's hbuilder first
from hbuilder import paths  # noqa: E402
from hbuilder.domain.catalogue import card_records_by_id  # noqa: E402
from hbuilder.errors import MissingInput, run_cli  # noqa: E402

sys.path.insert(0, str(paths.REFRESH_DIR))
DUMPS = paths.DUMPS
CARDS = paths.DATA / "cards.json"
ART_DIR = paths.TOOLS / "explorer" / "cards_explorer_art"
FETCHED = DUMPS / "octo_fetched"
ASSETS = DUMPS / "card_assets"
NATIVE = DUMPS / "card_art"
IMAGES = DUMPS / "card_images"
QUALITY = 80

# (asset family, output suffix): the portrait and the square the page serves.
FAMILIES = (("img_card_vert", ".webp"), ("img_card_thumb", ".sq.webp"))


def missing_ids() -> list[str]:
    have = {p.name for p in ART_DIR.glob("*.webp") if p.is_file() and p.stat().st_size}
    return sorted(
        cid for cid in card_records_by_id(CARDS) if any(cid + suffix not in have for _, suffix in FAMILIES)
    )


def asset_names(cid: str) -> list[str]:
    tail = cid[len("card-") :] if cid.startswith("card-") else cid
    return [f"{fam}_{tail}" for fam, _s in FAMILIES]


def _texture(name: str):
    import warnings

    warnings.filterwarnings("ignore")
    import UnityPy

    UnityPy.config.FALLBACK_UNITY_VERSION = "6000.3.15f1"
    import octo_crypto

    src = FETCHED / (name + ".bundle")
    if not src.exists():
        return None, "bundle not fetched"
    raw = src.read_bytes()
    env = UnityPy.load(io.BytesIO(octo_crypto.decrypt_bundle(raw, name)))
    best = None
    for obj in env.objects:
        if obj.type.name != "Texture2D":
            continue
        img = obj.read().image
        if img and (best is None or img.width * img.height > best.width * best.height):
            best = img
    return best, None if best is not None else "no Texture2D"


def sync(ids: list[str]) -> int:
    import octo_fetch

    try:
        _, catalogue, _ = octo_fetch.catalog()
    except MissingInput:
        catalogue = {}  # already-fetched bundles can still be rendered offline
    targets = []
    for cid in ids:
        faces = [(name, ART_DIR / (cid + suffix)) for (_, suffix), name in zip(FAMILIES, asset_names(cid))]
        landscape = f"img_card_full_{cid.removeprefix('card-')}"
        if landscape in catalogue or (FETCHED / (landscape + ".bundle")).is_file():
            faces.insert(0, (landscape, IMAGES / (landscape + ".webp")))
        targets.append([(name, dst) for name, dst in faces if not (dst.is_file() and dst.stat().st_size)])
    names = [name for faces in targets for name, _ in faces]
    todo = [n for n in names if not (FETCHED / (n + ".bundle")).exists()]
    if todo:
        print(f"fetching {len(todo)} bundle(s) for {len(ids)} card(s) at 1 req/s")
        octo_fetch.fetch(todo)
    ART_DIR.mkdir(parents=True, exist_ok=True)
    ASSETS.mkdir(parents=True, exist_ok=True)
    written, failed = 0, []
    for faces in targets:
        for name, dst in faces:
            img, why = _texture(name)
            if img is None:
                failed.append((name, why))
                break  # leave a missing face for the next refresh to retry
            # keep the native beside card_images' output, for a later export_art
            fam = name.rsplit("_", 1)[0]
            native_dir = NATIVE / fam / f"{img.width}x{img.height}"
            native_dir.mkdir(parents=True, exist_ok=True)
            img.save(native_dir / (name + ".png"))
            src = FETCHED / (name + ".bundle")
            if not (ASSETS / src.name).exists():
                shutil.copyfile(src, ASSETS / src.name)
            dst.parent.mkdir(parents=True, exist_ok=True)
            img.convert("RGBA").save(dst, "WEBP", quality=QUALITY)
            written += 1
    print(f"{written} image(s) written -> {ART_DIR}")
    for name, why in failed:
        print(f"  FAILED {name}: {why}")
    return 1 if failed else 0


def main() -> int:
    ids = missing_ids()
    if "--status" in sys.argv[1:] or not ids:
        print(
            f"{len(ids)} card(s) without art in {ART_DIR}"
            + (": " + ", ".join(ids) if ids else " -- nothing to do")
        )
        return 0
    print(f"{len(ids)} card(s) without art: {', '.join(ids)}")
    return sync(ids)


if __name__ == "__main__":
    run_cli(main)
