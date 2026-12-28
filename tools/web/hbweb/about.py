"""What this copy of holobuilder is and whether it can search: its version, and the compiled
kernels a search needs.

A search without the kernels gives the same teams, hours later and with several times the memory,
so the server starts none: the three routes that launch one answer 503 with what to do
(`needs_kernels`), and every page says it (`GET /api/app`, read by `hb-shell.js`).
`HBUILDER_NO_KERNEL=1` runs the Python reference on purpose and lifts both.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING

from hbuilder import paths

for _folder in (paths.WEB_DIR / "kernel", paths.APP_DIR):
    if str(_folder) not in sys.path:
        sys.path.insert(0, str(_folder))
import cbuild  # noqa: E402
import whats_new  # noqa: E402

if TYPE_CHECKING:
    from hbweb.router import Handler

# the kernels this server could not load -> why; `check_kernels` fills it when the server starts
MISSING: dict[str, str] = {}
# ... and those a search does without (`cbuild.OPTIONAL`)
ABSENT: dict[str, str] = {}


def check_kernels() -> dict[str, str]:
    """Load every kernel a search uses and remember the ones that did not."""
    MISSING.clear()
    ABSENT.clear()
    if not os.environ.get("HBUILDER_NO_KERNEL"):
        MISSING.update(cbuild.load_all())
        for name, why in cbuild.load_all(cbuild.OPTIONAL).items():
            print(
                f"{name} is missing ({why}): searches that use it run on the engine before it, slower",
                file=sys.stderr,
                flush=True,
            )
            ABSENT[name] = why
    for name, why in MISSING.items():
        print(f"search kernel missing: {name}: {why}", file=sys.stderr, flush=True)
    return MISSING


def screens_teams() -> bool:
    """Whether searches by the Max can take their teams from the team screen on this PC."""
    return not os.environ.get("HBUILDER_NO_KERNEL") and "teamscreen" not in ABSENT


def _remedy(platform: str = sys.platform) -> str:
    if (paths.APP_DIR / "VERSION").is_file():
        return (
            "Close holobuilder, then run holobuilder-setup.exe from its folder: it puts the missing files "
            "back and keeps your data."
        )
    if platform == "win32":
        return "Close holobuilder, run update.cmd and then setup.cmd, which says what is missing."
    return "Install gcc (Debian/Ubuntu: sudo apt install gcc), run ./setup.sh, then start holobuilder again."


def problem() -> str | None:
    """Why no search can run on this PC and what to do, or None."""
    if not MISSING:
        return None
    return (
        "The compiled part of the search is missing on this PC. Without it a search would take hours, "
        f"so none starts. {_remedy()}"
    )


def needs_kernels(route: Callable[[Handler], None]) -> Callable[[Handler], None]:
    """`route`, which starts a search, answering 503 while a kernel is missing."""

    def guarded(h: Handler) -> None:
        why = problem()
        if why is None:
            route(h)
            return
        h.body_or_empty()  # read before answering: Windows resets a socket closed with unread data
        h.reply_json(503, {"error": why, "kernels": sorted(MISSING)})

    guarded.__name__ = getattr(route, "__name__", "search")
    guarded.__doc__ = route.__doc__
    return guarded


def data_stamp() -> str:
    """Changes whenever the account or the game's data on this PC was written again: the newest of
    the files the pages are drawn from. A page that opened with another stamp shows old data."""
    from hbweb import config  # noqa: PLC0415

    newest = 0
    for path in (
        config.CARDS_PATH,
        config.OWNED_PATH,
        config.COLLECTION_PATH,
        config.SNAPSHOT_PATH,
        config.BOARD_STATE_PATH,
        config.INVENTORY_PATH,
        config.HOLOMEM_RATING_PATH,
        config.MUSIC_PATH,
        config.SONG_TITLES_PATH,
        config.CHARTS_PATH,
        config.CHARTS_ALL_PATH,
        config.EVENT_BONUS_PATH,
        config.EVENT_META_PATH,
    ):
        try:
            newest = max(newest, path.stat().st_mtime_ns)
        except OSError:
            continue
    return str(newest)


def serve_app(h: Handler) -> None:
    """`GET /api/app`: what every page's shell asks: this copy's version ("dev" in a development
    checkout), why it cannot search, if it cannot, the stamp of the data on disk (`data_stamp`)
    and whether a refresh is writing it now."""
    from hbweb import admin  # noqa: PLC0415

    h.reply_json(
        200,
        {
            "version": whats_new.installed(),
            "kernels": sorted(set(cbuild.SHIPPED) - set(MISSING) - set(ABSENT)),
            "problem": problem(),
            "data": data_stamp(),
            "refreshing": admin.REFRESH_LOCK.locked(),
        },
    )
