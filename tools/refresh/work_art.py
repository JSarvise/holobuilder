"""Holowork's own pictures -> dumps/work_art/: each work's cover and icon, the bait's thumbnail,
and the offer board's header strip and background.

Names: the master's `Work.assetId` (`work-001` .. `work-005`, one per slot) gives
`img_work_thumb_<asset>_lang-eng` (the cover, 1024x512, the work's name drawn in it; the
language-free name is the fallback) and `img_work_icon_<asset>` (the white icon the game draws
beside the work's name). `ParkFishingBait` names each bait's thumbnail
(`img_fishing_bait_thumb_bait-NNN`), the picture of a reward Fishing pays. `WorkDisplay` names
each area's board: `img_work_head_area-a0N` (the strip over the offers) and
`img_work_bg_area-a0N` (the board behind them); without the table, area a01. Tables come from the
refresh's own master export (`dumps/holodori/main_<T>.json`, its `holowork_tables` step), else a
hololive-dreams-master dump (`data/tables/<T>.json`).

The pictures are in the Octo catalogue, not in Addressables: fetched with `octo_fetch.fetch`
(the game's local cache first, md5-checked; else the CDN, 1 req/s, kept in dumps/octo_fetched),
extracted with UnityPy on `octo_crypto.decrypt_bundle` (the `gacha_art.py` pipeline) and saved as
WEBP (the header <= 2048 px wide, the background <= 1600, the rest <= 1024):

    dumps/work_art/work-003.webp        the cover
    dumps/work_art/work-003_icon.webp   the icon
    dumps/work_art/bait-008.webp        a bait
    dumps/work_art/head_area-a01.webp   the board's header strip
    dumps/work_art/bg_area-a01.webp     the board's background

Only pictures missing on disk are fetched. NOTHING here fails the refresh: a picture that cannot
be had is a printed line, and the page keeps its plain header.

    python work_art.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))  # this checkout's hbuilder first
from hbuilder import paths  # noqa: E402

sys.path.insert(0, str(paths.REFRESH_DIR))

DUMPS = paths.DUMPS
ART_DIR = DUMPS / "work_art"
FETCHED = DUMPS / "octo_fetched"
# the refresh's own master export (named fields), then a master-data dump (numbered fields)
MASTER_TABLES = (paths.HOLODORI, paths.MASTER_REPO / "data" / "tables")
MAX_W = 1024
# the board's pictures fill the page's width: larger, by the start of their file name
MAX_W_BY_PREFIX = {"head_": 2048, "bg_": 1600}
BAIT_THUMB = "img_fishing_bait_thumb_"
DEFAULT_AREA = "area-a01"


def _rows(tables, name: str) -> list[dict]:
    """The `data` of each row of one master table, from the first folder that has it: the
    refresh's own export (`main_<T>.json`, a list) or a master dump (`<T>.json`, `{rows: [...]}`)."""
    for folder in tables if isinstance(tables, (list, tuple)) else (tables,):
        for path in (folder / f"main_{name}.json", folder / f"{name}.json"):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            rows = doc.get("rows") if isinstance(doc, dict) else doc
            return [r.get("data") or {} for r in rows or [] if isinstance(r, dict)]
    return []


def work_assets(tables) -> list[str]:
    """The works' asset ids (`work-001` ..), sorted: `assetId` in the export, field 11 in a dump."""
    found = {str(d.get("assetId") or d.get("11") or "") for d in _rows(tables, "Work")}
    return sorted(a for a in found if a.startswith("work-"))


def bait_thumbs(tables) -> list[str]:
    """Each bait's thumbnail name (`img_fishing_bait_thumb_bait-008`), whatever field holds it."""
    out = set()
    for d in _rows(tables, "ParkFishingBait"):
        for v in d.values():
            if isinstance(v, str) and v.startswith(BAIT_THUMB):
                out.add(v)
    return sorted(out)


def board_areas(tables) -> list[str]:
    """The areas whose offer board `WorkDisplay` names (`area-a01` ..), whatever field holds
    them; area a01 when the table is missing."""
    found = {
        v
        for d in _rows(tables, "WorkDisplay")
        for v in d.values()
        if isinstance(v, str) and v.startswith("area-")
    }
    return sorted(found) or [DEFAULT_AREA]


def wanted(tables) -> dict[str, list[str]]:
    """{file name in work_art/: the catalogue names to try, in order}."""
    out: dict[str, list[str]] = {}
    for asset in work_assets(tables):
        out[f"{asset}.webp"] = [f"img_work_thumb_{asset}_lang-eng", f"img_work_thumb_{asset}"]
        out[f"{asset}_icon.webp"] = [f"img_work_icon_{asset}"]
    for thumb in bait_thumbs(tables):
        out[f"{thumb.removeprefix(BAIT_THUMB)}.webp"] = [thumb]
    if out:
        for area in board_areas(tables):
            out[f"head_{area}.webp"] = [f"img_work_head_{area}"]
            out[f"bg_{area}.webp"] = [f"img_work_bg_{area}"]
    return out


def _default_fetch(names: list[str]) -> None:
    import octo_fetch  # noqa: PLC0415

    octo_fetch.fetch(names)


def _default_extract(bundle_path: Path, name: str):
    import gacha_art  # noqa: PLC0415 -- the same UnityPy + octo_crypto extraction

    return gacha_art._default_extract(bundle_path, name)


def max_width(file: str) -> int:
    return next((w for p, w in MAX_W_BY_PREFIX.items() if file.startswith(p)), MAX_W)


def _save_webp(img, dst: Path) -> None:
    """No wider than `max_width` of its name, WEBP q85; never an upscale."""
    from PIL import Image  # noqa: PLC0415 -- Pillow is in requirements.txt

    top = max_width(dst.name)
    if img.width > top:
        img = img.resize((top, max(1, round(img.height * top / img.width))), Image.LANCZOS)
    dst.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGBA").save(dst, format="WEBP", quality=85, method=4)


def ensure_art(
    want: dict[str, list[str]], art_dir: Path, fetch=None, extract=None, fetched: Path = FETCHED, save=None
) -> dict[str, str | None]:
    """{file: file name, or None when no name gave a picture}. Only missing files are fetched."""
    fetch = fetch or _default_fetch
    extract = extract or _default_extract
    save = save or _save_webp
    todo = [f for f in want if not (art_dir / f).is_file()]
    if todo:
        try:
            fetch([n for f in todo for n in want[f]])
        except Exception as exc:  # noqa: BLE001 -- reported, never fatal
            print(f"work art: fetch failed: {type(exc).__name__}: {exc}")
    got: dict[str, str | None] = {}
    for file, names in want.items():
        if (art_dir / file).is_file():
            got[file] = file
            continue
        got[file] = None
        for n in names:
            try:
                img = extract(fetched / f"{n}.bundle", n)
            except Exception as exc:  # noqa: BLE001 -- one bad bundle must not stop the rest
                print(f"work art: {n}: {type(exc).__name__}: {exc}")
                img = None
            if img is None:
                continue
            save(img, art_dir / file)
            got[file] = file
            break
    return got


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        print(__doc__)
        return 2
    try:
        want = wanted(MASTER_TABLES)
        if not want:
            print("work art: no Work rows in the master export -- skipped")
            return 0
        got = ensure_art(want, ART_DIR)
    except Exception as exc:  # noqa: BLE001 -- never fail the refresh over art
        print(f"work art: skipped ({type(exc).__name__}: {exc})")
        return 0
    missing = sorted(f for f, v in got.items() if not v)
    print(f"work art: {len(got) - len(missing)} of {len(got)} in {ART_DIR}")
    if missing:
        print(f"work art: MISSING {', '.join(missing)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
