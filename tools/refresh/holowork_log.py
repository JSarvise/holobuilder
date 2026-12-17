"""Holowork as the account's `User/Get` shows it: the slots, the station levels, and a log of
every offer seen.

Each game account in each region has a document of its own, `dumps/holowork_state.<account>.json`
(`state_path`, named by `account_id`): the last read (`slots`, `facilities`, with the read time
in `_captured_at`) and `offers`, a log that only grows: one entry per offer the server rolled,
so the colour and difficulty frequencies can be counted later. Two accounts' offers never share
a file, and the page shows the document of the account the last snapshot read.

`write_state` reads, merges and replaces the document under a lock shared by every process
(`exclusive`), so two refreshes at once cannot drop each other's offers. The new document goes
to a temporary file of its own and replaces the old one in one `os.replace`; a failed write
leaves the old document whole. Only a missing document starts a new log. A document that is
not JSON, names another account, has another version or holds offers of another shape is left
as it is (`Unreadable`), and any other read or write error propagates to the caller: nothing is
renamed, moved or retried.

Two refreshes may reach the lock in the other order than they read the account. Each read
carries its time in nanoseconds (`_read_ns`), so the slots and stations always come from the
latest read, and an offer's `first_seen` and `last_seen` are the earliest and the latest read
that saw it, whichever process writes last.

An offer is identified by (slot, work id, `last_updated_time`): the server stamps the slot when
it rolls the offer, and a slot whose work is running keeps that stamp, so a retained offer seen
again in later reads stays one entry (`last_seen` moves, `reads` counts the reads that saw it).
`started` records whether some read saw the slot working on it: an offer seen only while
running was not a free draw the player could refuse. A running work also matches the slot's
latest entry with the same work and end time whatever its stamp, so a stamp that moves while
the work runs never counts as a new draw.

Proto3 omits zero and empty fields: a free slot has no `end_time` and no `card_ids`.
"""

from __future__ import annotations

import datetime
import errno
import hashlib
import json
import sys
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

import atomic_io

LOG_VERSION = 1
LOCK_WAIT_S = 30.0
STATE_NAME = "holowork_state"
# what a lock held by someone else raises: `msvcrt.locking` (EACCES, EDEADLOCK) and `flock`
# (EWOULDBLOCK, EAGAIN); every other error is a real one
_HELD = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, getattr(errno, "EDEADLOCK", errno.EDEADLK)}


class Busy(RuntimeError):
    """Another process holds the Holowork state's lock."""


class Unreadable(RuntimeError):
    """The Holowork state on disk is not a document this module wrote for this account."""


def account_id(host: str, public_user_id: str) -> str:
    """A local name for one game account in one region: not the id itself, a digest of both."""
    return hashlib.sha256(f"{host}\n{public_user_id}".encode()).hexdigest()[:16]


def state_path(dumps: Path, account: str) -> Path:
    """The Holowork document of one account (`account_id`)."""
    return dumps / f"{STATE_NAME}.{account}.json"


def _try_lock(stream: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt  # noqa: PLC0415

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl  # noqa: PLC0415

        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(stream: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt  # noqa: PLC0415

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl  # noqa: PLC0415

        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


@contextmanager
def exclusive(lock: Path, wait_s: float = LOCK_WAIT_S) -> Iterator[None]:
    """Hold `lock` (a file of its own: the state file itself is replaced while held) against
    every other process and handle; `Busy` after `wait_s` seconds of another holder. Any other
    error opening or locking the file propagates at once."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a+b") as stream:
        deadline = time.monotonic() + wait_s
        while True:
            try:
                _try_lock(stream)
                break
            except OSError as exc:
                if exc.errno not in _HELD:
                    raise
                if time.monotonic() >= deadline:
                    raise Busy(f"{lock.name} is held by another refresh") from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            _unlock(stream)


def read_state(path: Path) -> dict | None:
    """The state document, or None when there is no file. Any other read error propagates, and
    content that is not a JSON object raises `Unreadable`: neither may start a fresh log."""
    try:
        text = path.read_text("utf8")
    except FileNotFoundError:
        return None
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise Unreadable(f"{path.name} is not JSON") from exc
    if not isinstance(doc, dict):
        raise Unreadable(f"{path.name} is not a JSON object")
    return doc


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def normalise_slots(rows: Iterable[Mapping[str, Any]]) -> list[dict]:
    """The decoded `user_work_slot_list` rows with every field present, sorted by slot."""
    out = []
    for row in rows:
        number = _int(row.get("work_slot_number"))
        if number <= 0:
            continue
        cards = row.get("card_ids") or []
        if isinstance(cards, str):
            cards = [cards]
        out.append(
            {
                "slot": number,
                "work_id": str(row.get("work_id") or ""),
                "last_updated_time": _int(row.get("last_updated_time")),
                "end_time": _int(row.get("end_time")),
                "card_ids": [str(c) for c in cards if c],
            }
        )
    return sorted(out, key=lambda s: s["slot"])


def normalise_facilities(rows: Iterable[Mapping[str, Any]]) -> list[dict]:
    """The decoded `user_facility_list` rows as `{facility_id, level}`."""
    out = [
        {"facility_id": str(row.get("facility_id") or ""), "level": _int(row.get("current_level"))}
        for row in rows
    ]
    return sorted((f for f in out if f["facility_id"]), key=lambda f: f["facility_id"])


def offer_key(slot: Mapping[str, Any]) -> str:
    return f"{slot['slot']}|{slot['work_id']}|{slot['last_updated_time']}"


def _instant(stamp: Any) -> float | None:
    """An ISO 8601 read time as seconds since the epoch, or None."""
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return None


def _before(a: str, b: str) -> bool:
    """Read time `a` is earlier than `b`."""
    ta, tb = _instant(a), _instant(b)
    return ta < tb if ta is not None and tb is not None else a < b


def _read_order(doc: Mapping[str, Any]) -> int | None:
    """When the document's slots were read, in nanoseconds: `_read_ns`, else its `_captured_at`."""
    ns = doc.get("_read_ns")
    if type(ns) is int:
        return ns
    at = _instant(doc.get("_captured_at"))
    return None if at is None else int(at * 1_000_000_000)


def _running_entry(offers: list[dict], slot: Mapping[str, Any]) -> int | None:
    """The index of the slot's latest entry when it is this running work (same work id and
    end time), else None."""
    for i in range(len(offers) - 1, -1, -1):
        entry = offers[i]
        if _int(entry.get("slot")) != slot["slot"]:
            continue
        same = entry.get("work_id") == slot["work_id"] and _int(entry.get("end_time")) == slot["end_time"]
        return i if same else None
    return None


def merge(
    previous: Mapping[str, Any] | None,
    slots: list[dict],
    facilities: list[dict],
    captured_at: str,
    read_ns: int | None = None,
) -> dict:
    """The new state document: the slots and facilities of the latest read, this one or the
    one `previous` holds, and the offer log of `previous` with this read's offers added or
    updated. `read_ns` orders the reads; without it `captured_at` does."""
    log = previous.get("offers") if isinstance(previous, Mapping) else None
    old = [o for o in log if isinstance(o, Mapping)] if isinstance(log, list) else []
    index = {str(o.get("key")): i for i, o in enumerate(old) if o.get("key")}
    offers = [dict(o) for o in old]
    for slot in slots:
        if not slot["work_id"]:
            continue
        key = offer_key(slot)
        working = bool(slot["end_time"])
        at = index.get(key)
        if at is None and working:
            at = _running_entry(offers, slot)
        if at is not None:
            entry = offers[at]
            last, first = str(entry.get("last_seen") or ""), str(entry.get("first_seen") or "")
            if working and not _before(captured_at, last):
                entry["end_time"] = slot["end_time"]
            if not _before(captured_at, last):
                entry["last_seen"] = captured_at
            if not first or _before(captured_at, first):
                entry["first_seen"] = captured_at
            entry["reads"] = _int(entry.get("reads")) + 1
            entry["started"] = bool(entry.get("started")) or working
            continue
        index[key] = len(offers)
        offers.append(
            {
                "key": key,
                "slot": slot["slot"],
                "work_id": slot["work_id"],
                "rolled_at": slot["last_updated_time"],
                "first_seen": captured_at,
                "last_seen": captured_at,
                "reads": 1,
                "started": working,
                **({"end_time": slot["end_time"]} if working else {}),
            }
        )
    this = read_ns if read_ns is not None else _read_order({"_captured_at": captured_at})
    before = _read_order(previous) if isinstance(previous, Mapping) else None
    if isinstance(previous, Mapping) and this is not None and before is not None and before > this:
        # a later read is already written: its slots and stations stay
        slots = previous.get("slots", slots)
        facilities = previous.get("facilities", facilities)
        captured_at, this = previous.get("_captured_at", captured_at), before
    return {
        "version": LOG_VERSION,
        "_captured_at": captured_at,
        **({"_read_ns": this} if this is not None else {}),
        "slots": slots,
        "facilities": facilities,
        "offers": offers,
    }


_OFFER_FIELDS = {
    "key": str,
    "slot": int,
    "work_id": str,
    "rolled_at": int,
    "first_seen": str,
    "last_seen": str,
    "reads": int,
    "started": bool,
}


def _checked(doc: dict | None, account: str, name: str) -> dict | None:
    """`doc` when it is a document `merge` writes, of this account; else `Unreadable`."""
    if doc is None:
        return None
    problem = None
    offers = doc.get("offers")
    if doc.get("account") != account:
        problem = "names another account" if doc.get("account") else "names no account"
    elif doc.get("version") != LOG_VERSION:
        problem = f"has version {doc.get('version')!r}"
    elif not isinstance(doc.get("_captured_at"), str):
        problem = "has no read time"
    elif not all(
        isinstance(doc.get(k), list) and all(isinstance(r, dict) for r in doc[k])
        for k in ("slots", "facilities")
    ):
        problem = "has slots or stations of another shape"
    elif not isinstance(offers, list) or not all(
        isinstance(o, dict)
        and all(type(o.get(k)) is kind for k, kind in _OFFER_FIELDS.items())
        and type(o.get("end_time", 0)) is int
        for o in offers
    ):
        problem = "has offers of another shape"
    if problem:
        raise Unreadable(f"{name} {problem}")
    return doc


def _migrated(legacy: Path | None, account: str) -> dict | None:
    """A document from before the per-account files (`holowork_state.json`) when it names this
    account; one that names no account, or another, stays where it is and is never read."""
    if legacy is None:
        return None
    try:
        return _checked(read_state(legacy), account, legacy.name)
    except Unreadable:
        return None


def write_state(
    path: Path,
    account: str,
    slots: list[dict],
    facilities: list[dict],
    captured_at: str,
    legacy: Path | None = None,
    read_ns: int | None = None,
) -> dict:
    """Merge this read (taken at `read_ns`) into the account's document at `path` and write it:
    under the lock, a temporary file of its own, one `os.replace`. A document that is not this
    account's, of this version and shape raises `Unreadable` and stays as it is. A missing
    document continues `legacy` when that is this account's (once: the next write finds the
    account's own)."""
    with exclusive(path.with_name(path.name + ".lock")):
        previous = _checked(read_state(path), account, path.name)
        if previous is None:
            previous = _migrated(legacy, account)
        doc = {**merge(previous, slots, facilities, captured_at, read_ns), "account": account}
        atomic_io.write_text(path, json.dumps(doc, indent=1, ensure_ascii=False), "utf8", attempts=1)
    return doc
