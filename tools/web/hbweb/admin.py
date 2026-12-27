"""The account refresh (`POST /api/refresh`), the Park scan (`POST /api/park/scan`) and the
Users console (`GET /api/admin/me`, `GET /api/admin/users`, `POST /api/admin/user`).

⚠ The refresh is the one route that WRITES, and it writes in a SEPARATE PROCESS:
`refresh_all.py` owns the data-authority contract (it hashes `data/owned.json` before and
after, only APPENDS to `data/cards.json`), so the rules live in one place rather than
being re-implemented in a web handler. It spends the account credential, so anything
that can reach this port can spend it; the server binds loopback only, which is the
whole of the protection.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

from hbweb import config, gacha, scripts

if TYPE_CHECKING:
    from hbweb.router import Handler

# One account refresh at a time. A page reloaded mid-refresh with the button pressed again
# would start a SECOND refresh_all.py beside the first: two logins, two writers on the same
# dumps (a transient Errno 22 on dumps/inventory.json). The second is refused (409), like
# the gacha sync.
REFRESH_LOCK = threading.Lock()


def refresh_route(h: Handler) -> None:
    """`POST /api/refresh`, guarded: a second refresh is a 409, and any failure is JSON.
    An exception escaping a handler makes `http.server` emit an HTML error page, which the
    page reports as a JSON parse error naming a column number."""
    if not REFRESH_LOCK.acquire(blocking=False):
        h.reply_json(
            409,
            {
                "error": "a refresh is already running; wait for it to finish "
                "(the server console shows its progress)"
            },
        )
        return
    try:
        refresh(h)
    except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
        # the page went away before the reply (a reload): the refresh itself ran
        # to the end; `handle_error` logs the one line
        raise
    except Exception as exc:  # noqa: BLE001
        import traceback  # noqa: PLC0415

        detail = traceback.format_exc()
        print(detail, flush=True)
        h.reply_json(
            500,
            {
                "returncode": -1,
                "stdout": "",
                "stderr": f"{type(exc).__name__}: {exc}\n\n{detail}",
            },
        )
    finally:
        REFRESH_LOCK.release()


def refresh(h: Handler) -> None:
    """Read the account and its pulls from the game (`refresh_all.py --account-only`), with one
    login. The output is returned whatever the exit code: a partial refresh that names what
    moved is more useful than a bare failure. Pulls that could not be read never fail the
    refresh: the `gacha` block and `note` say so. The sync button's lock is held meanwhile; when
    a sync is already running the refresh leaves the pulls to it.

    The shared data (catalogue, songs, events, pictures) is not read here: the desktop app gets
    it from the holobuilder server (tools/app/app_settings.py), a clone from its full refresh
    (refresh.cmd / refresh.sh). In a clone without that data nothing is started, so nobody is
    logged out for a read that cannot be used, and `note` says when the account has outgrown it
    (`full_refresh_note`)."""
    if not config.app_mode() and config.missing_game_data():
        h.reply_json(503, {"error": f"No game data on this PC yet: run {config.FULL_REFRESH}."})
        return
    # `--merge-collection`: `state/collection.json` must reflect the account, so the
    # page's refresh button merges it. Without it a refresh moves every derived dump
    # forward and leaves the collection behind -- the solver would go on scoring a card
    # at level 1 that the account has at 70, and nothing in the output would say so.
    # The merge guesses nothing: every value is the account's own, read back from
    # `User/Get`, MERGED (not replaced), with one backup to
    # `dumps/collection_before_import.json`.
    args = ["--merge-collection", "--account-only"]
    lock = gacha.SYNC_LOCK
    synced = lock.acquire(blocking=False)
    if not synced:
        args += ["--skip", "gacha,gacha_art"]
    try:
        ran = scripts.run_recon_script(h, config.REFRESH_SCRIPT, "refresh", args)
    finally:
        if synced:
            lock.release()
    if ran is None:
        return
    code, stdout = ran
    gacha_block = gacha.refresh_block(code, stdout, synced)
    reply = {
        "returncode": code,
        "stdout": stdout[-20000:],
        "stderr": "",
        "gacha": gacha_block,
    }
    if code not in (3, 4):  # maintenance, no constants: nothing was read
        notes = []
        if synced and "error" in gacha_block:
            notes.append(f"Pulls not read: {gacha_block['error']}.")
        if not config.app_mode() and (lacks := full_refresh_note(time.time())):
            notes.append(lacks)
        if notes:
            reply["note"] = " ".join(notes)
    h.reply_json(200, reply)


def full_refresh_note(now: float) -> str | None:
    """What this clone's shared data lacks for the account just read, in one line for the page;
    None when nothing does. Never raises: a file it cannot read leaves the refresh's own answer
    as it is."""
    try:
        lacks = [
            what for what, lacking in (("New cards", _new_cards()), ("New event", _new_event(now))) if lacking
        ]
    except Exception as exc:  # noqa: BLE001 -- the refresh ran: its output must reach the page
        print(f"refresh note: {type(exc).__name__}: {exc}", flush=True)
        return None
    return f"{' and '.join(lacks).capitalize()}: run {config.FULL_REFRESH}." if lacks else None


def _new_cards() -> bool:
    """Whether the account holds a card the catalogue lacks, or one without a level (the level
    tables are older than the card). A card the last full refresh read and could not add to the
    catalogue (`cards_enriched.json` has it) does not count: running it again brings nothing."""
    held = (config.read_json(config.SNAPSHOT_PATH) or {}).get("cards") or []
    known = {c.get("id") for c in (config.read_json(config.CARDS_PATH) or {}).get("cards") or []}
    known |= {c.get("id") for c in config.read_json(config.CARDS_ENRICHED_PATH) or []}
    return any(c.get("card_id") not in known or "level" not in c for c in held)


def _new_event(now: float) -> bool:
    """Whether a chapter is open whose bonuses are not on this PC because the event list was last
    read before it started. The account's own border read (`event_cutoffs.py`) names the open
    chapters of its region."""
    region = (os.environ.get("HB_ACCOUNT_HOST") or "*").split(".", 1)[0]
    try:
        read_at = config.EVENT_INFO_PATH.stat().st_mtime
    except OSError:
        read_at = 0.0
    bonus = config.read_json(config.EVENT_BONUS_PATH) or {}
    groups = [str(g.get("group_id")) for g in bonus.get("groups") or []]
    for path in config.CUTOFFS_STORE_DIR.glob(f"{region}/*.meta.json"):
        ch = config.read_json(path) or {}
        start, end = (ch.get("start_time") or 0) / 1000, (ch.get("chapter_end_time") or 0) / 1000
        known = any(g.endswith(str(ch.get("chapter_id"))) for g in groups)
        if read_at < start <= now <= end and not known:
            return True
    return False


def park_scan_route(h: Handler) -> None:
    """`POST /api/park/scan`, the Park page's "Scan all areas": `park_scan.py` in its own
    process, which owns every guard (game closed, quest gate, master check, a repeat login only,
    once per game day, always back to the starting area). Off unless `HB_PARK_SCAN=1`. It logs
    in, so it shares the refresh's lock: never two logins at once."""
    if os.environ.get(config.PARK_SCAN_ENV) != "1":
        h.reply_json(403, {"error": "Scan all areas is off: turn it on in Settings"})
        return
    if not REFRESH_LOCK.acquire(blocking=False):
        h.reply_json(409, {"error": "a refresh or a scan is already running; wait for it to finish"})
        return
    try:
        ran = scripts.run_recon_script(h, config.PARK_SCAN_SCRIPT, "park-scan")
        if ran is None:
            return
        code, stdout = ran
        h.reply_json(
            200,
            {
                "returncode": code,
                "stdout": stdout[-8000:],
                "last": config.read_json(config.PARK_SCAN_LAST_PATH),
            },
        )
    except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
        raise
    except Exception as exc:  # noqa: BLE001
        import traceback  # noqa: PLC0415

        print(traceback.format_exc(), flush=True)
        h.reply_json(500, {"returncode": -1, "error": f"{type(exc).__name__}: {exc}"})
    finally:
        REFRESH_LOCK.release()


def admin_proxy(h: Handler, method: str, route: str) -> None:
    """The Users page (the admin console):
    api.holobuilder.dev/auth/<route> with THIS PC's key, which the server only honours for
    an admin. Reads state/server_api.json; writes nothing here (approvals live on the VPS)."""
    import urllib.error  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415

    conf = config.read_json(config.SERVER_API_PATH) or {}
    if not conf.get("token"):
        h.reply_json(200, {"admin": False, "error": "no server key on this PC"})
        return
    req = urllib.request.Request(
        conf["url"].rstrip("/") + "/auth/" + route,
        method=method,
        data=b"" if method == "POST" else None,
        headers={"Authorization": f"Bearer {conf['token']}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 -- our own host
            h.reply_json(200, json.loads(r.read()))
    except urllib.error.HTTPError as exc:
        h.reply_json(exc.code, {"error": (json.loads(exc.read() or b"{}") or {}).get("error", str(exc))})
    except OSError as exc:
        h.reply_json(502, {"error": f"server unreachable: {exc}"})


def serve_me(h: Handler) -> None:
    """`GET /api/admin/me`: this PC's standing on the holobuilder server."""
    admin_proxy(h, "GET", "me")


def serve_users(h: Handler) -> None:
    """`GET /api/admin/users`: every user the holobuilder server knows (admins only)."""
    admin_proxy(h, "GET", "admin/users")


def admin_user(h: Handler) -> None:
    """`POST /api/admin/user?id=<n>&action=approve|revoke|delete`."""
    q = parse_qs(urlparse(h.path).query)
    uid, action = (q.get("id") or [""])[0], (q.get("action") or [""])[0]
    if not uid.isdigit() or action not in ("approve", "revoke", "delete"):
        h.reply_json(400, {"error": "id and action (approve | revoke | delete) needed"})
    else:
        admin_proxy(h, "POST", f"admin/user?id={uid}&action={action}")
