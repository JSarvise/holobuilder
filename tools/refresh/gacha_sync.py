"""Sync the account's gacha data into data/gacha/ (append-only). Manual only: it runs as a
step of the refresh, on the refresh's login, or on its own from the web tool's sync button, with
one login; nothing schedules this.

Wire facts + safety: see gacha_wire.py. Store rules: see gacha_store.py.

    python gacha_sync.py            # full sync incl. banner art
    python gacha_sync.py --no-art
    python gacha_sync.py --art-only # only the art of the banners the last sync saw; no login

Last stdout line is `SUMMARY {json}` with the line-count deltas RE-READ FROM DISK, or
`SUMMARY {"error": why}` when the pulls could not be read; then nothing was written. It never
logs in a second time: when the account signs in elsewhere meanwhile, the game keeps its session.
(`--art-only` prints no summary.)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))  # this checkout's hbuilder first
from hbuilder import paths  # noqa: E402
from hbuilder.errors import run_cli  # noqa: E402

sys.path.insert(0, str(paths.REFRESH_DIR))
import account_snapshot as snap  # noqa: E402
import gacha_store as gs  # noqa: E402
import gacha_wire as gw  # noqa: E402

gw.widen_whitelist()

# Gacha/ListHistory returns at most this many entries (the newest), and only the last ~30 days
# (the window's start moving a day a day). It takes no request, so
# pulls older than the window can only ever enter the store from a sync that ran while they
# were still inside it -- which is why a long-unsynced account can lose history.
HISTORY_CAP = 100
HISTORY_DAYS = 30


def history_gap(
    server_hist: list[dict], stored: list[dict], last_sync: int | None = None, synced_at: int | None = None
) -> bool:
    """True when pulls may have been lost between syncs: the server's oldest entry is newer
    than everything the store holds AND the window could have dropped something -- it came
    back FULL (the 100 cap), or the last sync (`last_sync`, epoch s) is older than the 30-day
    window at `synced_at`. Otherwise a window that starts past the store only means nothing
    was pulled in between. An empty store has nothing to have a gap against."""
    if not stored or not server_hist:
        return False
    oldest_server = min(h["draw_time"] for h in server_hist)
    newest_stored = max(p["draw_time"] for p in stored)
    if oldest_server <= newest_stored:
        return False
    full = len(server_hist) >= HISTORY_CAP
    stale = last_sync is not None and synced_at is not None and synced_at - last_sync > HISTORY_DAYS * 86400
    return full or stale


def _counters(banners: list[dict], synced_at: int) -> list[dict]:
    rows = []
    for b in banners:
        rows.append(
            {
                "gacha_id": b.get("gacha_id"),
                "synced_at": synced_at,
                "gacha_point": b.get("gacha_point"),
                "buttons": [
                    {
                        "id": x.get("gacha_button_id"),
                        "drawn_count": x.get("drawn_count"),
                        "limit_count": x.get("limit_count"),
                    }
                    for x in b.get("gacha_buttons", [])
                ],
            }
        )
    return rows


def alias_gacha_ids(path: Path) -> list[str]:
    """The ids named by the hand-maintained banner_aliases.json (absent -> []). READ ONLY.

    Hand-maintained means hand-breakable: a half-typed JSON file is REPORTED and treated as
    empty, never allowed to abort a sync that has already written the store."""
    if not path.is_file():
        return []
    try:
        doc = json.loads(path.read_bytes().decode("utf8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        print(f"banner_aliases.json could not be read: {type(exc).__name__}: {exc}")
        return []
    if not isinstance(doc, dict):
        print("banner_aliases.json could not be read: top level is not an object")
        return []
    return [
        v["gacha_id"] for k, v in doc.items() if k != "_doc" and isinstance(v, dict) and v.get("gacha_id")
    ]


def apply_sync(
    store_dir: Path, synced_at: int, list_resp: dict, hist_resp: dict, rates: dict[str, dict]
) -> dict:
    files = {
        k: store_dir / n
        for k, n in (
            ("pulls", gs.PULLS),
            ("banners", gs.BANNERS),
            ("rates", gs.RATES),
            ("counters", gs.COUNTERS),
        )
    }
    before = {k: gs.count_lines(p) for k, p in files.items()}
    live = gw.live_banners(list_resp)
    gs.append_jsonl(files["banners"], gs.banner_rows(live, gs.read_jsonl(files["banners"]), synced_at))
    stored_pulls = gs.read_jsonl(files["pulls"])
    last_sync = max((r.get("synced_at") or 0 for r in gs.read_jsonl(files["counters"])), default=0) or None
    gap = history_gap(hist_resp.get("histories", []), stored_pulls, last_sync, synced_at)
    gs.append_jsonl(
        files["pulls"], gs.new_pulls(hist_resp.get("histories", []), stored_pulls, live, synced_at)
    )
    gs.append_jsonl(
        files["rates"], [{"gacha_id": gid, "synced_at": synced_at, **tables} for gid, tables in rates.items()]
    )
    gs.append_jsonl(files["counters"], _counters(live, synced_at))
    snap_dir = store_dir / gs.SNAPSHOTS
    snap_dir.mkdir(parents=True, exist_ok=True)
    with open(snap_dir / f"{synced_at}.json", "ab") as fh:  # fresh name per sync; append mode by rule
        fh.write(
            json.dumps(
                {"synced_at": synced_at, "list": list_resp, "history": hist_resp},
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf8")
        )
    after = {k: gs.count_lines(p) for k, p in files.items()}
    out = {k: after[k] - before[k] for k in files}
    out["possible_gap"] = gap
    if gap:
        print(
            f"⚠ POSSIBLE GAP: the server's history (the last {HISTORY_DAYS} days, at most "
            f"{HISTORY_CAP} pulls) starts after everything stored -- pulls drawn between the "
            "last sync and that window are not recoverable from the wire."
        )
    return out


SESSION_ENDED = "the sign-in had ended (the game was probably opened meanwhile)"


def session_ended(pt: bytes | None, err: str | None) -> bool:
    """Whether the server no longer takes the token: grpc-status 16, or an empty answer to a
    call that always has one."""
    return pt == b"" or (err or "").startswith("grpc-status 16 ")


def fetch_all(host, token, ident, mver) -> tuple[dict, dict, dict]:
    """(banners, history, rate tables). The history goes first, being the one read that cannot be
    made up for later; an account without pulls may answer it empty, so the banner list, which is
    never empty, is what tells whether the session held. RuntimeError when either is refused. A
    session that ends during the rates leaves out the tables not read yet: the store keeps the
    earlier ones."""
    hist, err = gw.fire(host, gw.HISTORY, b"", token, ident, mver)
    if hist is None:
        raise RuntimeError(SESSION_ENDED if session_ended(hist, err) else f"Gacha/ListHistory: {err}")
    pt, err = gw.fire(host, gw.LIST, b"", token, ident, mver)
    if session_ended(pt, err):
        raise RuntimeError(SESSION_ENDED)
    if pt is None:
        raise RuntimeError(f"Gacha/List: {err}")
    list_resp, hist_resp = gw.decode(pt, gw.LIST_RESP), gw.decode(hist, gw.HIST_RESP)
    rates: dict[str, dict] = {}
    for b in gw.live_banners(list_resp):
        gid = b["gacha_id"]
        req = gw.gacha_id_request(gid)
        row = {}
        for tag, path in (("normal", gw.NORMAL_PROB), ("card_select", gw.SELECT_PROB)):
            pt, err = gw.fire(host, path, req, token, ident, mver)
            if session_ended(pt, err):
                print(f"rate tables: stopped at {gid} ({SESSION_ENDED})")
                return list_resp, hist_resp, rates
            row[tag] = gw.decode(pt, gw.PROB_RESP) if pt is not None else {"error": err}
            time.sleep(0.25)
        rates[gid] = row
    return list_resp, hist_resp, rates


def last_live_ids(store: Path) -> list[str]:
    """The banners the store's last sync saw live."""
    rows = gs.read_jsonl(store / gs.COUNTERS)
    last = max((r.get("synced_at") or 0 for r in rows), default=0)
    return [r["gacha_id"] for r in rows if (r.get("synced_at") or 0) == last and r.get("gacha_id")]


def fetch_art(live_ids: list[str], store: Path) -> dict:
    """The banners' missing pictures -> the summary's art keys. ART IS NEVER FATAL: the store is
    already written, and a missing Octo catalogue or an unreadable bundle must not cost the user
    the sync that just succeeded. Any failure is NAMED in `art_error`."""
    out: dict = {}
    try:
        import gacha_art  # noqa: PLC0415

        art_dir = store / gs.ART
        out["art"] = gacha_art.ensure_art(live_ids, art_dir)
        # Closed banners: the server refuses their rate tables but the Octo catalogue still
        # ships their art. banner_aliases.json is HAND-maintained -- read only, never written.
        alias_ids = alias_gacha_ids(store / gs.ALIASES)
        if alias_ids:
            out["art_aliases"] = gacha_art.ensure_art(alias_ids, art_dir)
    except Exception as exc:  # noqa: BLE001 -- reported in the summary, never fatal
        out["art_error"] = f"{type(exc).__name__}: {exc}"
        print(f"art step failed: {out['art_error']}")
    return out


def not_read(why: str, code: int) -> int:
    print(f"Pulls not read: {why}")
    print("SUMMARY " + json.dumps({"error": why}, ensure_ascii=False))
    return code


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    art = ap.add_mutually_exclusive_group()
    art.add_argument("--no-art", action="store_true")
    art.add_argument("--art-only", action="store_true", help="the last sync's banner art; no login")
    ap.add_argument("--store", default=str(gs.STORE_DIR))
    args = ap.parse_args()
    store = Path(args.store)
    synced_at = int(time.time())

    if args.art_only:
        fetch_art(last_live_ids(store), store)
        return 0

    try:
        host, ident, mver, token = snap.session("main")
        print(f"signed in ({host})")
        list_resp, hist_resp, rates = fetch_all(host, token, ident, mver)
    except snap.GameMaintenance:
        return not_read("the game is in maintenance", 3)
    except (RuntimeError, OSError) as exc:
        return not_read(str(exc) or type(exc).__name__, 1)
    live = gw.live_banners(list_resp)
    print(f"live banners: {[b['gacha_id'] for b in live]}")
    print(f"history entries from server: {len(hist_resp.get('histories', []))}")
    summary = apply_sync(store, synced_at, list_resp, hist_resp, rates)
    summary["synced_at"] = synced_at
    if not args.no_art:
        summary |= fetch_art([b["gacha_id"] for b in live], store)
    print("SUMMARY " + json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    run_cli(main)
