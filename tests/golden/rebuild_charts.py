"""Rebuild a sandbox's chart files from its `.sus` copies with the code under test.

    python <sandbox>/tests/golden/rebuild_charts.py

Run from inside a sandbox (`sandbox.build`): `build_charts` finds its dumps beside its own file,
so it reads the sandbox's frozen `charts_cdn/*.sus`, `music_coef.json`, `songs.json` and
`holodori/main_Music.json`, and overwrites the sandbox's `lattice_charts.json`, `charts.json` and
`charts_all.json` the way `build_charts.py --rebuild-caches --all-out` writes them. The golden
answers are then scored on the charts the code under test builds, so a change to the chart
pipeline (`sus_parse`, `chart_timeline`, `build_charts`) shows in them; code that builds the
frozen files byte for byte leaves every answer as it was. Prints each file's SHA-256.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

BOX = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(BOX / "src"), str(BOX / "tools" / "refresh")]

import build_charts  # noqa: E402


def main() -> int:
    dumps = Path(build_charts.DUMPS)
    if not dumps.resolve().is_relative_to(BOX):
        raise SystemExit(f"refusing to write outside the sandbox: {dumps}")
    cache = build_charts.build_chart_cache()
    # `build` reads the lattice from disk, so it goes first
    Path(build_charts.CHART_CACHE).write_bytes(json.dumps(cache).encode("utf-8"))
    for name, difficulty in (("charts.json", "EXPERT"), ("charts_all.json", "ALL")):
        document = build_charts.build(difficulty)
        (dumps / name).write_bytes(json.dumps(document, separators=(",", ":")).encode("utf-8"))
    for name in ("lattice_charts.json", "charts.json", "charts_all.json"):
        print(f"{name} {hashlib.sha256((dumps / name).read_bytes()).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
