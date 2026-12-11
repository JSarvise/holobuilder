"""Build the chart library `src/` scores against.

`domain/song.py` scores a team on a concrete chart; this module builds those
charts from two caches (rebuilt here with `--rebuild-caches`):

* `dumps/lattice_charts.json` — `{t, w, cues, f, h, fv, r}` per chart, parsed from the
  `.sus` files in `dumps/charts_cdn/` (`build_chart_cache`). Times and cues are
  **seconds** (the beat→second conversion is `sus_parse._set_times`) on the axis the
  client judges a note on: a note's time is when it is judged (`LONG_END_LEAD`) and a
  cue sits half a grid step before its chord (`SPECIAL_CUE_LEAD`). `f` lists
  the indices of the FLICK notes — the one kind whose PERFECT weight depends on
  the client (1050 mobile / 1000 PC). `h` counts the slides' invisible points
  (`sus_parse.hidden_points`), which weigh in the divisor and score nothing.
  `fv` is the Multi Live fever section `[start, end]` from the `#mmm0C`/`#mmm0D`
  markers (`fever_window`), null when they are invalid and the client uses its default.
  `r` is the `CHART_RULES` the record was built with; a record without it, or with an
  older one, is stale (`rebuild_caches_if_stale`).
* `dumps/music_coef.json` — `{chart_name: (difficulty_level, permil, K)}` from
  master `MusicDifficulty` field 3, `Music` field 17 and `MusicDifficultyChart` field 7
  (`chart_coef`). Re-read from the master on every `--rebuild-caches` run, since the game
  can retune a chart that already exists; an older two-element value reads as K = 10000.

The one real computation is recovering `perfect_permil` from the cache's `w`.
The cache stores the pre-multiplied weight

    w = perfect_permil x (1 + ComboCoefficient(i + 1))

and under the full-perfect premise the combo at note `i` IS `i + 1`, so the
permil divides out exactly.

Usage
-----
    python build_charts.py                       # EXPERT only -> dumps/charts.json
    python build_charts.py --difficulty ALL      # every difficulty
    python build_charts.py --all-out dumps/charts_all.json   # both, in one pass
    python build_charts.py --rebuild-caches      # re-parse the .sus files when new ones arrived
    python build_charts.py --verify              # round-trip through the loader

EXPERT is the default because the ranking mode is **always Expert**, and
because all four difficulties is 4x the file for charts no mode reads.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))  # this checkout's hbuilder first
from hbuilder import paths  # noqa: E402

HERE = str(paths.REFRESH_DIR)
sys.path.insert(0, HERE)
import chart_coef  # noqa: E402 -- beside this script

DUMPS = str(paths.DUMPS)
CHART_CACHE = os.path.join(DUMPS, "lattice_charts.json")
MUSIC_CACHE = os.path.join(DUMPS, "music_coef.json")
OUT = os.path.join(DUMPS, "charts.json")

from hbuilder.domain.song import (  # noqa: E402
    DEFAULT_FEVER_WINDOW,
    LIVE_COMBO_TIERS,
    ChartLibrary,
    charts_from_mapping,
)

# charts-2: each note is `[time, permil, flick]` — `permil` the PC-column
# base recovered below and `flick` 0/1 from the lattice cache's `"f"` index list, so the
# scorer can weigh a FLICK at 1050 (mobile, the default) or 1000 (PC) at run time
# (`ScoringConfig.platform`). No platform is baked into this file. charts-1 files
# (`[time, permil]`) still load and read as flick-less.
SCHEMA_VERSION = "charts-2"


def combo_coefficient(combo: int) -> float:
    """`LIVE_COMBO_TIERS` read the way `CalcScore` reads it — highest tier
    reached. Imported from the domain, not re-typed, so the two cannot drift."""
    out = 0.0
    for threshold, permil in LIVE_COMBO_TIERS:
        if combo >= threshold:
            out = permil / 1000.0
    return out


# `LiveNote` PERFECT row, PC column (the platform-neutral base; mobile differs only in FLICK,
# 1050, which the scorer applies at run time from each chart's `f` list). LONG_RELAY and
# LONG_CONTINUE are the two tick types and carry the same weight. A wrong weight does not
# cancel against `NotesPerfectCoefficientSum`: it moves score share along the time axis,
# which decides what an ACTIVE window is worth.
PERFECT_PERMIL = {
    "NORMAL": 1000,
    "FLICK": 1000,
    "LONG_START": 1000,
    "LONG_RELAY": 100,
    "LONG_CONTINUE": 100,
    "LONG_END": 1000,
    "LONG_FLICK_END": 1000,
}


# The rules that place notes and cues on the time axis, recorded in every lattice record (`r`)
# so a cache built under older rules is rebuilt rather than reported current:
#   1 (no `r`): cues rounded to 4 decimals, long ends at their chart time, every channel-1
#     note on a slide position dropped as its copy;
#   2: cues at `SPECIAL_CUE_LEAD` before their chord, long ends at `LONG_END_LEAD` before
#     their chart time, only the copies of visible slide notes of the same width dropped
#     (`sus_parse.classify`).
CHART_RULES = 2

# A SPECIAL cue is stored half a step of the 1e-6 s note grid before its chord. Every
# consumer reads the window as `[cue, cue + duration)` with `bisect_left` on the note times,
# so the chord on the cue is always inside and a note exactly `duration` later always outside,
# which is what the client does. Stored on the chord itself, the note at `cue + duration`
# would fall inside or outside depending on how the double sum rounds (1-2 ulp).
SPECIAL_CUE_LEAD = 5e-7

# The client judges a slide's end (LONG_END, LONG_FLICK_END) about one 60 Hz frame before its
# chart time, whatever the frame rate, and every other note at its chart time. A skill window
# covers a note by the time it is judged, so a long end on the opening of an ACTIVE or a
# SPECIAL reads outside it and one on a window's end reads inside. The lead is applied to the
# note's time before the notes are ordered: combo order is judgement order.
LONG_END_LEAD = 1.0 / 60.0
LONG_END_KINDS = ("LONG_END", "LONG_FLICK_END")

# The Multi Live section markers: `#mmm0C` cells 01/02 = charge start/end, `#mmm0D` cells
# 01/02 = fever start/end, in the order the client's validator requires them.
_FEVER_POINTS = (("0C", "01"), ("0C", "02"), ("0D", "01"), ("0D", "02"))


def fever_window(events: list[dict]) -> list[float] | None:
    """`[fever start, fever end]` in seconds from a chart's `chart_timeline.events`, or
    `None` when the markers are invalid and the client falls back to its default section.

    As the client's section parser: every 0C/0D cell must be 01 or 02, each of the four
    points must appear exactly once, and they must come in order (charge start, charge
    end, fever start, fever end); anything else discards them all."""
    marks = [e for e in events if e["channel"] in ("0C", "0D")]
    if any(e["value"] not in ("01", "02") for e in marks):
        return None
    found = {}
    for e in marks:
        point = (e["channel"], e["value"])
        if point in found:
            return None
        found[point] = e
    if set(found) != set(_FEVER_POINTS):
        return None
    beats = [found[p]["beat"] for p in _FEVER_POINTS]
    if beats != sorted(beats):
        return None
    return [found[("0D", "01")]["time"], found[("0D", "02")]["time"]]


def build_chart_cache() -> dict:
    """{name: {"t": [note times], "w": [note weights], "cues": [5 cue times], "f": [flick
    indices], "h": invisible slide points, "fv": [fever start, end] or null, "r": CHART_RULES}}
    parsed from `dumps/charts_cdn/*.sus` (`fv` null: no valid section markers, the client's
    default). Note times are judgement times (`LONG_END_LEAD`) and the notes are in that order;
    cues sit `SPECIAL_CUE_LEAD` before their chord.

    Only the charts carrying five ascending `#mmm0B` cues; the four tutorial `m9999`
    difficulties carry two and are skipped, exactly as `SongChart.__post_init__` demands."""
    sys.path.insert(0, HERE)
    import chart_timeline as ct  # noqa: PLC0415
    import sus_parse as sp  # noqa: PLC0415

    charts_dir = os.path.join(DUMPS, "charts_cdn")
    out = {}
    names = sorted(n for n in os.listdir(charts_dir) if n.endswith(".sus"))
    for i, name in enumerate(names):
        path = os.path.join(charts_dir, name)
        try:
            text = open(path, encoding="utf-8", errors="replace").read()
            chart = sp.parse(text)
            kinds = sp.classify(chart)
            events = ct.events(text, chart)
            cues = sorted(e["time"] - SPECIAL_CUE_LEAD for e in events if e["channel"] == "0B")
        except Exception:
            continue
        if len(cues) != 5 or sorted(cues) != cues:
            continue
        # judgement time, then the chart's own order among notes judged at the same time
        judged = []
        for order, (kind, note) in enumerate(kinds):
            permil = PERFECT_PERMIL.get(kind)
            if permil is None:
                continue
            lead = LONG_END_LEAD if kind in LONG_END_KINDS else 0.0
            judged.append((round(note.time - lead, 6), order, kind, permil))
        judged.sort()
        times, weights, flicks, combo = [], [], [], 0
        for time, _order, kind, permil in judged:
            if kind == "FLICK":
                flicks.append(combo)  # index of this note in t/w (0-based)
            combo += 1
            times.append(time)
            weights.append(permil * (1.0 + combo_coefficient(combo)))
        if not times or sum(weights) <= 0:
            continue
        out[name[:-4]] = {
            "t": times,
            "w": weights,
            "cues": cues,
            "f": flicks,
            "h": sp.hidden_points(chart),
            "fv": fever_window(events),
            "r": CHART_RULES,
        }
        if (i + 1) % 50 == 0:
            print(f"  parsed {i + 1}/{len(names)} ...", file=sys.stderr)
    return out


def load_music_coefficients() -> dict:
    """{chart asset name: (difficulty_level, live_score_coefficient_permil, K permyriad)}.

    Read from `dumps/music_coef.json` if present, else rebuilt from the game's local
    master cache (`chart_coef.read_master`) and written there."""
    if os.path.exists(MUSIC_CACHE):
        return chart_coef.read_cache(MUSIC_CACHE)
    out = chart_coef.read_master()
    chart_coef.write_cache(MUSIC_CACHE, out)
    return out


def refresh_music_coefficients() -> list[str]:
    """Re-read every chart's coefficients from the master and rewrite `music_coef.json` when
    one moved; returns the change lines (`chart_coef.change_lines`).

    A PC that cannot read the master keeps the file it has and says so: the coefficients
    then come from whatever was synced or built before."""
    try:
        fresh = chart_coef.read_master()
    except Exception as exc:  # noqa: BLE001 -- keep the cache, never fail the build on it
        print(f"  music_coef.json kept: the master is not readable here ({type(exc).__name__}: {exc})")
        return []
    if not fresh:
        print("  music_coef.json kept: the master returned no chart rows")
        return []
    before = chart_coef.read_cache(MUSIC_CACHE)
    lines = chart_coef.change_lines(before, fresh)
    if fresh != before:
        chart_coef.write_cache(MUSIC_CACHE, fresh)
        print(f"  music_coef.json re-read from the master: {len(fresh)} charts")
    else:
        print(f"  music_coef.json matches the master: {len(fresh)} charts")
    for line in lines:
        print(f"  {line}")
    return lines


MUSIC_MASTER = str(paths.HOLODORI / "main_Music.json")

_SINGER_TYPE = {
    "MusicSingerType_MUSIC_SINGER_TYPE_SOLO": "solo",
    "MusicSingerType_MUSIC_SINGER_TYPE_GROUP": "group",
    "MusicSingerType_MUSIC_SINGER_TYPE_ALL": "all",
}


def _casts() -> tuple[dict[str, tuple[list[str], str]], list[str]]:
    """`music_id -> (singers, scope)` from master `Music`, plus what was refused.

    `characterIds` is the song's cast and `musicSingerType` its scope. Over
    182 rows: 128 SOLO, 40 GROUP, 14 ALL.

    ⚠ Two shapes are REPORTED rather than guessed at, because `SongChart`
    refuses both and inventing a reading to get past it would be a silent
    guess:

      * **14 ALL songs carry an EMPTY `characterIds`** — the whole roster is
        implied. `SongChart` requires a non-empty cast whenever a scope is set,
        and materialising "the roster" here would be this tool deciding what the
        roster is. Left absent; the `all` bucket is already pooled by
        `_board_bonus` and is leader-invariant anyway.
      * **4 SOLO songs name TWO singers** — the FUWAMOCO duo, whose "solo" songs
        are the pair's. These ARE populated: the client's
        `CalculateCurrentEffectValue` sums over the song's own singers, filtered
        by `musicSingerType_`, under ONE cap, so a duo `solo` correctly sums both
        members' `solo`-scope nodes and clamps once — exactly what
        `song_score_bonus_for` does. `SongChart` admits a 1- or 2-singer solo.
        ⚠ Not yet checked against a server capture with duo solo nodes bought;
        it rests on the decompiled aggregation. 3+ singers stays a mislabel guard.

    Everything else is populated exactly.
    """
    if not os.path.exists(MUSIC_MASTER):
        return {}, [f"{os.path.basename(MUSIC_MASTER)}: absent, no song casts populated"]

    with open(MUSIC_MASTER, encoding="utf-8") as fh:
        raw = json.load(fh)
    rows = raw if isinstance(raw, list) else (raw.get("rows") or list(raw.values())[0])

    casts: dict[str, tuple[list[str], str]] = {}
    refused: list[str] = []
    for row in rows:
        data = row.get("data") or {}
        scope = _SINGER_TYPE.get(data.get("musicSingerType") or "")
        singers = [str(c) for c in (data.get("characterIds") or [])]
        music_id = str(row.get("id") or "")
        if scope is None:
            refused.append(f"{music_id}: unknown musicSingerType {data.get('musicSingerType')!r}")
            continue
        if not singers:
            refused.append(f"{music_id}: singer_type {scope!r} with an empty cast")
            continue
        if scope == "solo" and not 1 <= len(set(singers)) <= 2:
            refused.append(
                f"{music_id}: singer_type 'solo' names {len(singers)} "
                f"singers {singers} (admits 1, or 2 for a duo)"
            )
            continue
        casts[music_id] = (singers, scope)
    # The Music master export can lag a release: a song present only in songs.json (from
    # Master/Get) would get no cast, and its singer's yellow / singer reds / Score Bonus
    # scope would never fire. Fill the songs it lacks from songs.json, under the same checks.
    songs_path = os.path.join(os.path.dirname(os.path.dirname(MUSIC_MASTER)), "songs.json")
    try:
        with open(songs_path, encoding="utf-8") as fh:
            ours = json.load(fh)
    except (OSError, ValueError):
        ours = {}
    ours = ours.get("songs", ours) if isinstance(ours, dict) else ours
    for song in ours.values() if isinstance(ours, dict) else ours or ():
        music_id = str((song or {}).get("id") or "")
        if not music_id or music_id in casts:
            continue
        singer = song.get("singer") or {}
        scope = str(singer.get("type") or "").lower() or None
        singers = [str(c) for c in (singer.get("character_ids") or [])]
        if scope in ("solo", "group", "all") and singers and (scope != "solo" or 1 <= len(set(singers)) <= 2):
            casts[music_id] = (singers, scope)
    return casts, refused


def build(difficulty: str = "EXPERT") -> dict:
    if not os.path.exists(CHART_CACHE):
        raise SystemExit(
            f"{CHART_CACHE} missing — run `python build_charts.py --rebuild-caches` "
            f"once to build it (a few minutes)."
        )
    if not os.path.exists(MUSIC_CACHE):
        raise SystemExit(f"{MUSIC_CACHE} missing — run `python build_charts.py --rebuild-caches`.")

    with open(CHART_CACHE, encoding="utf-8") as fh:
        cache = json.load(fh)
    with open(MUSIC_CACHE, encoding="utf-8") as fh:
        music = json.load(fh)

    casts, cast_skipped = _casts()

    wanted = difficulty.upper()
    charts: dict[str, dict] = {}
    skipped: list[str] = list(cast_skipped)
    for name in sorted(cache):
        # `chart_m0001_expert` -> ("m0001", "EXPERT")
        parts = name.split("_")
        if len(parts) < 3:
            skipped.append(f"{name}: unparseable name")
            continue
        music_id, chart_difficulty = parts[1], parts[2].upper()
        if wanted != "ALL" and chart_difficulty != wanted:
            continue
        if name not in music:
            # Named, never dropped silently: a chart with no master row would
            # otherwise vanish from the library and take its song with it.
            skipped.append(f"{name}: absent from music_coef.json")
            continue

        raw = cache[name]
        level, permil, k_permyriad = chart_coef.as_coef(music[name])
        if "f" not in raw:
            # A lattice cache from before the flick index list existed: refusing
            # is the honest failure — a flick-less chart would silently score
            # every flick at the PC weight on the mobile default.
            raise SystemExit(
                f"{CHART_CACHE} predates the per-note flick flag ({name} has no 'f'); "
                f"re-run `python build_charts.py --rebuild-caches`."
            )
        if "fv" not in raw:
            raise SystemExit(
                f"{CHART_CACHE} predates the Multi Live fever section ({name} has no 'fv'); "
                f"re-run `python build_charts.py --rebuild-caches`."
            )
        if "h" not in raw:
            # a lattice cache from before the invisible-point count: refused, like "f"
            # (`rebuild_caches_if_stale` treats such a cache as stale and rebuilds it)
            raise SystemExit(
                f"{CHART_CACHE} predates the invisible slide-point count ({name} has no 'h'); "
                f"re-run `python build_charts.py --rebuild-caches`."
            )
        flick_at = set(int(i) for i in raw["f"])
        notes = [
            [
                float(time),
                int(round(weight / (1.0 + combo_coefficient(index + 1)))),
                1 if index in flick_at else 0,
            ]
            for index, (time, weight) in enumerate(zip(raw["t"], raw["w"]))
        ]
        if not notes:
            skipped.append(f"{name}: no notes")
            continue
        record = {
            "music_id": music_id,
            "difficulty": chart_difficulty,
            "difficulty_level": int(level),
            "live_score_coefficient_permil": int(permil),
            # `MusicDifficultyChart` field 7: the chart's factor on every note, in 1/10000
            "score_coefficient_permyriad": int(k_permyriad),
            "notes": notes,
            "special_cues": [float(cue) for cue in raw.get("cues", ())],
            # the slides' invisible points: in the divisor, never scored
            "hidden_points": int(raw["h"]),
            # the Multi Live fever section; the client's default when the markers are invalid
            "fever": [float(t) for t in (raw["fv"] or DEFAULT_FEVER_WINDOW)],
        }
        cast = casts.get(music_id)
        if cast is not None:
            record["singers"], record["singer_type"] = cast
        charts[ChartLibrary.key(music_id, chart_difficulty)] = record

    return {
        "schema_version": SCHEMA_VERSION,
        "source": "lattice_charts.json + music_coef.json",
        "difficulty": wanted,
        "skipped": skipped,
        "charts": charts,
    }


def rebuild_caches_if_stale() -> bool:
    """Rebuild the two parsed-chart caches when charts_cdn has outgrown them.

    New .sus files would otherwise leave the solver scoring the old set while every
    counter says OK (refresh_all names this; here it is acted on). The four `m9999`
    tutorial difficulties are skipped by design, so the cache is expected to sit
    exactly four below the .sus count. `music_coef.json` is rebuilt from the local
    master (`load_music_coefficients`) whenever the lattice is, since a new song is
    new in both, and re-read from it on every other run (`refresh_music_coefficients`),
    since the master can retune an existing chart. Returns True when a rebuild happened."""
    sus_dir = os.path.join(DUMPS, "charts_cdn")
    if not os.path.isdir(sus_dir):
        print("  charts_cdn/ missing -- nothing to rebuild")
        return False
    on_disk = sum(1 for n in os.listdir(sus_dir) if n.endswith(".sus"))
    expected = on_disk - 4
    parsed = -1
    old_rules = False
    if os.path.exists(CHART_CACHE):
        try:
            with open(CHART_CACHE, encoding="utf-8") as fh:
                cached = json.load(fh)
            parsed = len(cached)
            if any("f" not in rec for rec in cached.values()):
                print("  lattice cache STALE: records lack the per-note flick list 'f'")
                parsed = -1
            elif any("h" not in rec for rec in cached.values()):
                print("  lattice cache STALE: records lack the invisible slide-point count 'h'")
                parsed = -1
            elif any("fv" not in rec for rec in cached.values()):
                print("  lattice cache STALE: records lack the Multi Live fever section 'fv'")
                parsed = -1
            elif any(rec.get("r") != CHART_RULES for rec in cached.values()):
                print(f"  lattice cache STALE: records built under older chart rules (want r={CHART_RULES})")
                old_rules = True
        except Exception:  # noqa: BLE001 -- unreadable counts as stale
            parsed = -1
    if old_rules and parsed >= expected:
        # Same charts, older timing and parsing rules: only the lattice is rebuilt. The
        # coefficients are the master's and stay as they are, re-read below like every run.
        os.replace(CHART_CACHE, CHART_CACHE + ".stale")
        cache = build_chart_cache()
        import atomic_io  # noqa: PLC0415 -- beside this script

        atomic_io.write_text(CHART_CACHE, json.dumps(cache), "utf-8")
        print(f"  rebuilt: lattice {len(cache)} charts under chart rules r={CHART_RULES}")
        if os.path.exists(MUSIC_CACHE):
            refresh_music_coefficients()
        else:
            load_music_coefficients()
        return True
    if parsed >= expected:
        print(f"  lattice cache current: {parsed} parsed vs {on_disk} .sus (-4 tutorial)")
        # The coefficients are the master's, not the .sus files': re-read them every run.
        if os.path.exists(MUSIC_CACHE):
            refresh_music_coefficients()
        # The two caches are rebuilt together but they can FAIL apart, and then the
        # lattice check alone declares everything current forever: a rebuild that writes
        # the lattice and dies on the master read before music_coef leaves every later run
        # seeing "lattice current", skipping the rebuild, and `build()` stopping with
        # "music_coef.json missing". Rebuild the missing half on its own rather than
        # requiring the lattice to go stale again.
        if not os.path.exists(MUSIC_CACHE):
            print("  music_coef.json MISSING while the lattice is current -- rebuilding it")
            coef = load_music_coefficients()
            print(f"  rebuilt: music_coef {len(coef)} rows")
            return True
        return False
    print(
        f"  lattice cache STALE: {parsed} parsed vs {expected} expected -- rebuilding "
        f"({on_disk} .sus, a few minutes)"
    )
    for path in (CHART_CACHE, MUSIC_CACHE):
        if os.path.exists(path):
            os.replace(path, path + ".stale")
    cache = build_chart_cache()
    import atomic_io  # noqa: PLC0415 -- beside this script

    atomic_io.write_text(CHART_CACHE, json.dumps(cache), "utf-8")
    coef = load_music_coefficients()  # rebuilds + writes when absent
    print(f"  rebuilt: lattice {len(cache)} charts, music_coef {len(coef)} rows")
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="build_charts.py")
    parser.add_argument(
        "--difficulty", default="EXPERT", help="EASY/NORMAL/HARD/EXPERT, or ALL (default EXPERT)"
    )
    parser.add_argument("--out", default=OUT)
    parser.add_argument(
        "--all-out",
        default=None,
        help="ALSO write every difficulty to this path (Path B's absolute "
        "per-song scorer needs EASY/NORMAL/HARD; the ranking library "
        "stays EXPERT-only so its digest and size do not move). "
        "Kept in the same command so the two files cannot drift.",
    )
    parser.add_argument(
        "--verify", action="store_true", help="read the file back through domain.charts_from_mapping"
    )
    parser.add_argument(
        "--rebuild-caches",
        action="store_true",
        help="if charts_cdn holds .sus files the lattice cache has not parsed, "
        "rebuild dumps/lattice_charts.json (build_chart_cache) "
        "and dumps/music_coef.json (from the local master) first",
    )
    args = parser.parse_args(argv)

    if args.rebuild_caches:
        rebuild_caches_if_stale()

    import atomic_io  # noqa: PLC0415 -- beside this script

    document = build(args.difficulty)
    # whole or not at all: the server reads these while a refresh rebuilds them
    atomic_io.write_text(args.out, json.dumps(document, separators=(",", ":")), "utf-8")

    charts = document["charts"]
    notes = sum(len(c["notes"]) for c in charts.values())
    flicks = sum(1 for c in charts.values() for n in c["notes"] if n[2])
    with_flicks = sum(1 for c in charts.values() if any(n[2] for n in c["notes"]))
    size = os.path.getsize(args.out) / 1e6
    print(
        f"{len(charts)} charts, {notes:,} notes ({flicks:,} flicks on {with_flicks} charts) "
        f"-> {args.out} ({size:.1f} MB)"
    )
    for line in document["skipped"]:
        print(f"  SKIPPED {line}")

    if args.all_out and args.all_out != args.out:
        every = build("ALL")
        atomic_io.write_text(args.all_out, json.dumps(every, separators=(",", ":")), "utf-8")
        # The check that keeps the two files honest: the all-difficulty build must
        # reproduce the ranking library EXACTLY on the difficulty it also covers.
        # If it ever does not, one of the two is scoring a different chart.
        shared = {k: v for k, v in every["charts"].items() if k in charts}
        agree = sum(1 for k, v in shared.items() if v == charts[k])
        print(
            f"{len(every['charts'])} charts (every difficulty) -> {args.all_out} "
            f"({os.path.getsize(args.all_out) / 1e6:.1f} MB); "
            f"{agree}/{len(charts)} identical to {args.out}"
        )
        if agree != len(charts):
            print("  ⚠ the two chart files DISAGREE on a shared chart — do not use either")
            return 1

    if args.verify:
        library = charts_from_mapping(document, source=args.out)
        cues = sum(1 for c in library.charts.values() if len(c.special_cues) == 5)
        print(f"  loader accepts {len(library)} charts; {cues} carry the expected 5 SPECIAL cues")
        for key, chart in library.charts.items():
            if len(chart.special_cues) != 5:
                print(f"  ⚠ {key}: {len(chart.special_cues)} cues, not 5")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
