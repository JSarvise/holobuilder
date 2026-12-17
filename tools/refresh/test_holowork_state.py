"""The account refresh keeps Holowork's slots, station levels and an offer log
(`account_snapshot.write_holowork_state`, `holowork_log`), decoded from synthetic `User/Get`
bytes."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import account_snapshot as snap  # noqa: E402
import holowork_log  # noqa: E402

WORK_SLOT_LIST = 190125018
FACILITY_LIST = 324813027


def _varint_field(fn: int, value: int) -> bytes:
    return snap.write_varint(fn << 3) + snap.write_varint(value)


def _bytes_field(fn: int, value: bytes) -> bytes:
    return snap.write_varint((fn << 3) | 2) + snap.write_varint(len(value)) + value


def _slot(number: int, work_id: str, rolled: int, end: int = 0, cards: tuple[str, ...] = ()) -> bytes:
    body = _varint_field(2, number) + _varint_field(3, rolled) + _bytes_field(4, work_id.encode())
    if end:
        body += _varint_field(5, end)
    for c in cards:
        body += _bytes_field(6, c.encode())
    return body


def _userdata(slots: list[bytes], facilities: list[tuple[str, int]]) -> bytes:
    schema = snap.load_userdata_schema()
    by_name = {v: k for k, v in schema.items()}
    assert by_name["user_work_slot_list"] == WORK_SLOT_LIST
    assert by_name["user_facility_list"] == FACILITY_LIST
    inner = b"".join(_bytes_field(WORK_SLOT_LIST, s) for s in slots)
    inner += b"".join(
        _bytes_field(FACILITY_LIST, _bytes_field(2, f.encode()) + _varint_field(3, lv))
        for f, lv in facilities
    )
    # a card, so the UserData level has three known collections
    inner += _bytes_field(by_name["user_card_list"], _bytes_field(2, b"card-00001-3-nrml-0000-00"))
    return _bytes_field(1, inner)


ROLL = 1_797_000_000_000
YELLOW = "work-slot-3-grp-gen_1-facility-lv03-rank_04-item-skill_tree_content"
GREEN = "work-slot-3-grp-gen_1-facility-lv03-rank_04-item-skill_tree_allmember"
SINGING = "work-slot-1-grp-myth-facility-lv02-rank_02-item-skill_tree_leader"


def test_decode_reads_slots_and_facilities():
    blob = _userdata(
        [
            _slot(1, SINGING, ROLL, ROLL + 60_000 + 8 * 3_600_000, ("card-a", "card-b")),
            _slot(3, YELLOW, ROLL),
        ],
        [("facility-a01-gamersstation", 2)],
    )
    decoded = snap.decode_snapshot(blob)
    slots = holowork_log.normalise_slots(decoded["work_slots"])
    assert [s["slot"] for s in slots] == [1, 3]
    assert slots[0]["card_ids"] == ["card-a", "card-b"] and slots[0]["end_time"] > ROLL
    # proto3 leaves a free slot's end time and cards out: they read as 0 and []
    assert slots[1] == {
        "slot": 3,
        "work_id": YELLOW,
        "last_updated_time": ROLL,
        "end_time": 0,
        "card_ids": [],
    }
    assert holowork_log.normalise_facilities(decoded["facilities"]) == [
        {"facility_id": "facility-a01-gamersstation", "level": 2}
    ]


ACCT = "acct-x"
OTHER = "acct-y"


def _doc(tmp_path: Path, account: str = ACCT) -> dict:
    return json.loads(holowork_log.state_path(tmp_path, account).read_text("utf8"))


def _files(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in tmp_path.iterdir())


def test_a_retained_offer_is_logged_once(monkeypatch, tmp_path):
    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    first = snap.decode_snapshot(_userdata([_slot(3, YELLOW, ROLL)], [("f", 1)]))
    snap.write_holowork_state({**first, "_account": ACCT}, "main")
    # the same offer, now started: one entry, marked started, seen by two reads
    second = snap.decode_snapshot(_userdata([_slot(3, YELLOW, ROLL, ROLL + 36_000_000, ("c",))], [("f", 1)]))
    snap.write_holowork_state({**second, "_account": ACCT}, "main")
    doc = _doc(tmp_path)
    assert len(doc["offers"]) == 1
    assert doc["offers"][0]["reads"] == 2 and doc["offers"][0]["started"] is True
    assert doc["_captured_at"][:2] == "20" and doc["slots"][0]["card_ids"] == ["c"]
    # a new roll of the same work id later is a new draw
    third = snap.decode_snapshot(_userdata([_slot(3, YELLOW, ROLL + 6 * 3_600_000)], [("f", 1)]))
    snap.write_holowork_state({**third, "_account": ACCT}, "main")
    doc = _doc(tmp_path)
    assert [o["rolled_at"] for o in doc["offers"]] == [ROLL, ROLL + 6 * 3_600_000]
    assert doc["offers"][1]["started"] is False


def test_an_account_without_holowork_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    snap.write_holowork_state({"cards": [{"card_id": "x"}], "_account": ACCT}, "main")
    assert _files(tmp_path) == []


def test_a_read_that_names_no_account_writes_nothing(monkeypatch, tmp_path, capsys):
    """Two reads without an identity never meet in one log: neither is written."""
    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    snap.write_holowork_state(_offer_read(GREEN, ROLL), "main")
    snap.write_holowork_state(_offer_read(YELLOW, ROLL + 1), "main")
    assert _files(tmp_path) == []
    assert capsys.readouterr().out.count("names no account") == 2


def test_the_document_is_named_by_the_account_not_by_the_profile(monkeypatch, tmp_path):
    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    snap.write_holowork_state(_offer_read(GREEN, ROLL, ACCT), "us")
    assert _files(tmp_path) == [f"holowork_state.{ACCT}.json", f"holowork_state.{ACCT}.json.lock"]


def test_merge_keeps_the_previous_log_and_skips_empty_slots():
    prev = holowork_log.merge(
        None, holowork_log.normalise_slots([{"work_slot_number": 1, "work_id": SINGING}]), [], "t1"
    )
    nxt = holowork_log.merge(
        prev,
        holowork_log.normalise_slots([{"work_slot_number": 2}, {"work_slot_number": 3, "work_id": GREEN}]),
        [],
        "t2",
    )
    assert [o["work_id"] for o in nxt["offers"]] == [SINGING, GREEN]
    assert nxt["offers"][0]["last_seen"] == "t1" and nxt["_captured_at"] == "t2"


def test_a_running_work_whose_stamp_moves_stays_one_entry():
    end = ROLL + 36_000_000
    rows = [
        {
            "work_slot_number": 3,
            "work_id": YELLOW,
            "last_updated_time": ROLL,
            "end_time": end,
            "card_ids": ["c"],
        }
    ]
    doc = holowork_log.merge(None, holowork_log.normalise_slots(rows), [], "t1")
    rows[0]["last_updated_time"] = ROLL + 60_000
    doc = holowork_log.merge(doc, holowork_log.normalise_slots(rows), [], "t2")
    assert len(doc["offers"]) == 1 and doc["offers"][0]["reads"] == 2
    # another work in the same slot, or the same work with another end, is a new entry
    rows[0]["end_time"] = end + 3_600_000
    doc = holowork_log.merge(doc, holowork_log.normalise_slots(rows), [], "t3")
    assert len(doc["offers"]) == 2


def test_a_document_that_is_not_a_json_object_is_kept_byte_for_byte(monkeypatch, tmp_path, capsys):
    """Nothing renames, copies or replaces it: each refresh says so in one line and goes on."""
    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    path = holowork_log.state_path(tmp_path, ACCT)
    for junk in (b"[]", b"{not json", b"\x00\x01\x02"):
        path.write_bytes(junk)
        snap.write_holowork_state(_offer_read(GREEN, ROLL, ACCT), "main")
        snap.write_holowork_state(_offer_read(YELLOW, ROLL + 1, ACCT), "main")
        assert path.read_bytes() == junk
        assert _files(tmp_path) == [path.name, path.name + ".lock"]
    assert capsys.readouterr().out.count("not written, the previous file is kept") == 6


def _foreign_documents(tmp_path: Path) -> dict[str, bytes]:
    """Valid JSON objects at this account's path that this writer did not write for it."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(snap, "DUMPS", tmp_path)
        snap.write_holowork_state(_offer_read(GREEN, ROLL, OTHER), "main")
        snap.write_holowork_state(_offer_read(YELLOW, ROLL + 1, OTHER), "main")
        theirs = holowork_log.state_path(tmp_path, OTHER).read_bytes()
        snap.write_holowork_state(_offer_read(GREEN, ROLL, ACCT), "main")
        ours = json.loads(holowork_log.state_path(tmp_path, ACCT).read_text("utf8"))
    for p in tmp_path.iterdir():
        p.unlink()
    by_key = {o["key"]: o for o in ours["offers"]}
    return {
        "another account's, restored under this name": theirs,
        "offers as a map by key": json.dumps({**ours, "offers": by_key}).encode(),
        "offers without their fields": json.dumps({**ours, "offers": [1, None]}).encode(),
        "an offer missing its read count": json.dumps(
            {**ours, "offers": [{k: v for k, v in o.items() if k != "reads"} for o in ours["offers"]]}
        ).encode(),
        "another version": json.dumps({**ours, "version": 2}).encode(),
        "no account": json.dumps({k: v for k, v in ours.items() if k != "account"}).encode(),
        "a log only": b'{"offers": 3}',
    }


FOREIGN = (
    "another account's, restored under this name",
    "offers as a map by key",
    "offers without their fields",
    "an offer missing its read count",
    "another version",
    "no account",
    "a log only",
)


@pytest.mark.parametrize("what", FOREIGN)
def test_a_document_this_writer_did_not_write_for_this_account_is_left_alone(
    monkeypatch, tmp_path, capsys, what
):
    """Another account's document under this account's name, another version or offers of
    another shape: its bytes stay, the refresh says so in one line and goes on."""
    raw = _foreign_documents(tmp_path)[what]
    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    path = holowork_log.state_path(tmp_path, ACCT)
    capsys.readouterr()
    path.write_bytes(raw)
    snap.write_holowork_state(_offer_read(SINGING, ROLL + 5, ACCT, slot=1), "main")
    assert path.read_bytes() == raw
    assert _files(tmp_path) == [path.name, path.name + ".lock"]
    assert capsys.readouterr().out.count("not written, the previous file is kept") == 1


def _offer_read(work_id: str, rolled: int, owner: str | None = None, slot: int = 3) -> dict:
    doc: dict = {"work_slots": [{"work_slot_number": slot, "work_id": work_id, "last_updated_time": rolled}]}
    return {**doc, "_account": owner} if owner else doc


def _logged(path: Path) -> list[int]:
    return [o["rolled_at"] for o in json.loads(path.read_text("utf8"))["offers"]]


def test_a_failed_read_keeps_the_log_instead_of_starting_a_new_one(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    path = holowork_log.state_path(tmp_path, ACCT)
    snap.write_holowork_state(_offer_read(GREEN, ROLL, ACCT), "main")
    before = path.read_bytes()
    real = Path.read_text
    reads = []

    def refused(self, *a, **kw):
        if self == path:
            reads.append(self)
            raise PermissionError(13, "in use", str(self))
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", refused)
    snap.write_holowork_state(_offer_read(YELLOW, ROLL + 1, ACCT), "main")
    assert "not written, the previous file is kept" in capsys.readouterr().out
    assert path.read_bytes() == before and len(reads) == 1
    assert _files(tmp_path) == [path.name, path.name + ".lock"]
    monkeypatch.setattr(Path, "read_text", real)
    snap.write_holowork_state(_offer_read(YELLOW, ROLL + 1, ACCT), "main")
    assert _logged(path) == [ROLL, ROLL + 1]


def test_an_unusable_dumps_folder_returns_control_at_once(monkeypatch, tmp_path, capsys):
    """A file where the folder should be, or a lock file that cannot be opened: one line, and
    the refresh goes on; nothing is tried twice."""
    import time

    blocker = tmp_path / "dumps"
    blocker.write_bytes(b"a file, not a folder")
    monkeypatch.setattr(snap, "DUMPS", blocker)
    start = time.monotonic()
    snap.write_holowork_state(_offer_read(GREEN, ROLL, ACCT), "main")
    assert time.monotonic() - start < 5
    assert blocker.read_bytes() == b"a file, not a folder"
    assert "not written" in capsys.readouterr().out

    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    real_open = Path.open
    opens = []

    def denied(self, *a, **kw):
        if self.name.endswith(".lock"):
            opens.append(self)
            raise PermissionError(13, "denied", str(self))
        return real_open(self, *a, **kw)

    monkeypatch.setattr(Path, "open", denied)
    snap.write_holowork_state(_offer_read(GREEN, ROLL, ACCT), "main")
    assert len(opens) == 1 and "not written" in capsys.readouterr().out


def test_the_lock_waits_only_for_another_holder(tmp_path, monkeypatch):
    import errno

    import pytest

    calls = []

    def broken(stream):
        calls.append(stream)
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(holowork_log, "_try_lock", broken)
    with pytest.raises(OSError, match="I/O error"):
        with holowork_log.exclusive(tmp_path / "x.lock", wait_s=5):
            pass
    assert len(calls) == 1


def test_two_refreshes_at_once_keep_both_offers(monkeypatch, tmp_path):
    """The first writer is held inside its merge while the second one runs: the second waits
    for the lock and reads the first one's offer, so all three are logged."""
    import threading

    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    path = holowork_log.state_path(tmp_path, ACCT)
    snap.write_holowork_state(_offer_read(GREEN, ROLL, ACCT), "main")
    inside, gate = threading.Event(), threading.Event()
    merge = holowork_log.merge

    def held(*args, **kw):
        if threading.current_thread().name == "first":
            inside.set()
            gate.wait(5)
        return merge(*args, **kw)

    monkeypatch.setattr(holowork_log, "merge", held)
    first = threading.Thread(
        target=snap.write_holowork_state, args=(_offer_read(YELLOW, ROLL + 1, ACCT), "main"), name="first"
    )
    second = threading.Thread(
        target=snap.write_holowork_state,
        args=(_offer_read(SINGING, ROLL + 2, ACCT, slot=1), "main"),
        name="second",
    )
    first.start()
    assert inside.wait(5)
    second.start()
    second.join(0.5)  # it waits on the lock (a writer without one finishes here)
    gate.set()
    first.join(10)
    second.join(10)
    assert sorted(_logged(path)) == [ROLL, ROLL + 1, ROLL + 2]


SECOND = 1_000_000_000


@pytest.mark.parametrize("apart_ns", [SECOND, SECOND // 2], ids=["a second apart", "within one second"])
def test_a_writer_of_an_earlier_read_does_not_move_the_slots_back(monkeypatch, tmp_path, apart_ns):
    """The refresh that read at 10:00:00 is held before the lock while the one that read later
    writes the slot working and the station at level 3. When the first one writes, the slot
    still works, the station stays at 3, and the offer was first seen at the earlier read and
    last seen at the later one."""
    import threading

    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    t0 = 1_797_000_000 * SECOND
    clock = {"first": t0, "second": t0 + apart_ns}
    real_ns = snap.time.time_ns
    monkeypatch.setattr(snap.time, "time_ns", lambda: clock.get(threading.current_thread().name) or real_ns())
    gate, waiting = threading.Event(), threading.Event()
    exclusive = holowork_log.exclusive

    def held(*args, **kw):
        if threading.current_thread().name == "first":
            waiting.set()
            gate.wait(5)
        return exclusive(*args, **kw)

    monkeypatch.setattr(holowork_log, "exclusive", held)
    free = snap.decode_snapshot(_userdata([_slot(3, YELLOW, ROLL)], [("facility-a", 2)]))
    working = snap.decode_snapshot(
        _userdata([_slot(3, YELLOW, ROLL, ROLL + 36_000_000, ("card-a",))], [("facility-a", 3)])
    )
    first = threading.Thread(
        target=snap.write_holowork_state, args=({**free, "_account": ACCT}, "main"), name="first"
    )
    second = threading.Thread(
        target=snap.write_holowork_state, args=({**working, "_account": ACCT}, "main"), name="second"
    )
    first.start()
    assert waiting.wait(5)
    second.start()
    second.join(10)
    gate.set()
    first.join(10)
    doc = _doc(tmp_path)
    assert doc["slots"][0]["card_ids"] == ["card-a"] and doc["slots"][0]["end_time"]
    assert doc["facilities"] == [{"facility_id": "facility-a", "level": 3}]
    assert doc["_read_ns"] == t0 + apart_ns
    (offer,) = doc["offers"]
    assert offer["started"] is True and offer["reads"] == 2
    first_seen = holowork_log._instant(offer["first_seen"])
    last_seen = holowork_log._instant(offer["last_seen"])
    assert first_seen is not None and last_seen is not None
    assert first_seen == t0 // SECOND and last_seen == (t0 + apart_ns) // SECOND


def test_a_read_merged_after_a_later_one_keeps_the_later_slots_and_widens_the_dates():
    newer = holowork_log.merge(
        None,
        holowork_log.normalise_slots(
            [
                {
                    "work_slot_number": 3,
                    "work_id": YELLOW,
                    "last_updated_time": ROLL,
                    "end_time": ROLL + 9,
                    "card_ids": ["c"],
                }
            ]
        ),
        [{"facility_id": "f", "level": 3}],
        "2026-12-16T10:00:01+01:00",
        read_ns=2,
    )
    older = holowork_log.merge(
        newer,
        holowork_log.normalise_slots([{"work_slot_number": 3, "work_id": YELLOW, "last_updated_time": ROLL}]),
        [{"facility_id": "f", "level": 2}],
        "2026-12-16T10:00:00+01:00",
        read_ns=1,
    )
    assert (older["slots"], older["facilities"]) == (newer["slots"], newer["facilities"])
    assert (older["_captured_at"], older["_read_ns"]) == ("2026-12-16T10:00:01+01:00", 2)
    (offer,) = older["offers"]
    assert offer["first_seen"] == "2026-12-16T10:00:00+01:00"
    assert offer["last_seen"] == "2026-12-16T10:00:01+01:00"
    assert offer["end_time"] == ROLL + 9 and offer["started"] is True


def test_each_account_keeps_its_own_log(monkeypatch, tmp_path):
    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    snap.write_holowork_state(_offer_read(GREEN, ROLL, ACCT), "main")
    snap.write_holowork_state(_offer_read(YELLOW, ROLL + 1, OTHER), "main")
    snap.write_holowork_state(_offer_read(SINGING, ROLL + 2, ACCT, slot=1), "main")
    assert _logged(holowork_log.state_path(tmp_path, ACCT)) == [ROLL, ROLL + 2]
    assert _logged(holowork_log.state_path(tmp_path, OTHER)) == [ROLL + 1]
    assert _doc(tmp_path)["account"] == ACCT and _doc(tmp_path, OTHER)["account"] == OTHER


def test_a_write_cut_between_accounts_loses_no_offer(monkeypatch, tmp_path, capsys):
    """A1, B1, then a full disk on A2: both documents stay as they were; the retry, B2 and A3
    leave every offer in its own account's document and no other file."""
    import os

    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    a, b = holowork_log.state_path(tmp_path, ACCT), holowork_log.state_path(tmp_path, OTHER)
    snap.write_holowork_state(_offer_read(GREEN, ROLL, ACCT), "main")
    snap.write_holowork_state(_offer_read(YELLOW, ROLL + 1, OTHER), "main")
    real = os.replace

    def full(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", full)
    snap.write_holowork_state(_offer_read(GREEN, ROLL + 2, ACCT), "main")
    assert "not written" in capsys.readouterr().out
    monkeypatch.setattr(os, "replace", real)
    assert (_logged(a), _logged(b)) == ([ROLL], [ROLL + 1])
    snap.write_holowork_state(_offer_read(GREEN, ROLL + 2, ACCT), "main")
    snap.write_holowork_state(_offer_read(YELLOW, ROLL + 3, OTHER), "main")
    snap.write_holowork_state(_offer_read(GREEN, ROLL + 4, ACCT), "main")
    assert (_logged(a), _logged(b)) == ([ROLL, ROLL + 2, ROLL + 4], [ROLL + 1, ROLL + 3])
    assert _files(tmp_path) == sorted([a.name, a.name + ".lock", b.name, b.name + ".lock"])


def test_a_denied_read_of_the_incoming_account_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    b = holowork_log.state_path(tmp_path, OTHER)
    snap.write_holowork_state(_offer_read(GREEN, ROLL, ACCT), "main")
    snap.write_holowork_state(_offer_read(YELLOW, ROLL + 1, OTHER), "main")
    before = b.read_bytes()
    real = Path.read_text

    def refused(self, *a, **kw):
        if self == b:
            raise PermissionError(13, "in use", str(self))
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", refused)
    snap.write_holowork_state(_offer_read(YELLOW, ROLL + 3, OTHER), "main")
    monkeypatch.setattr(Path, "read_text", real)
    assert b.read_bytes() == before and _logged(holowork_log.state_path(tmp_path, ACCT)) == [ROLL]


def test_an_account_without_slots_gets_an_empty_state_of_its_own(monkeypatch, tmp_path):
    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    snap.write_holowork_state(_offer_read(GREEN, ROLL, ACCT), "main")
    snap.write_holowork_state({"work_slots": [], "facilities": [], "_account": OTHER}, "main")
    doc = _doc(tmp_path, OTHER)
    assert (doc["slots"], doc["offers"], doc["account"]) == ([], [], OTHER)
    assert _logged(holowork_log.state_path(tmp_path, ACCT)) == [ROLL]


def _legacy(tmp_path: Path, account: str | None, rolled: int = ROLL) -> bytes:
    doc = holowork_log.merge(
        None, holowork_log.normalise_slots(_offer_read(GREEN, rolled)["work_slots"]), [], "t0"
    )
    raw = json.dumps({**doc, **({"account": account} if account else {})}, indent=1).encode()
    (tmp_path / "holowork_state.json").write_bytes(raw)
    return raw


def test_the_single_log_of_this_account_is_continued_once_and_left_on_disk(monkeypatch, tmp_path):
    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    raw = _legacy(tmp_path, ACCT)
    snap.write_holowork_state(_offer_read(YELLOW, ROLL + 1, ACCT), "main")
    assert _logged(holowork_log.state_path(tmp_path, ACCT)) == [ROLL, ROLL + 1]
    assert (tmp_path / "holowork_state.json").read_bytes() == raw
    # once: the account's own document is read from then on
    _legacy(tmp_path, ACCT, ROLL + 7)
    snap.write_holowork_state(_offer_read(YELLOW, ROLL + 2, ACCT), "main")
    assert _logged(holowork_log.state_path(tmp_path, ACCT)) == [ROLL, ROLL + 1, ROLL + 2]


def test_a_single_log_of_no_account_or_another_is_left_alone(monkeypatch, tmp_path):
    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    for owner in (None, OTHER):
        for p in tmp_path.iterdir():
            p.unlink()
        raw = _legacy(tmp_path, owner)
        snap.write_holowork_state(_offer_read(YELLOW, ROLL + 1, ACCT), "main")
        assert _logged(holowork_log.state_path(tmp_path, ACCT)) == [ROLL + 1]
        assert (tmp_path / "holowork_state.json").read_bytes() == raw


def test_the_snapshot_names_its_account_by_host_and_public_id():
    one = {"user": [{"public_user_id": "123456789"}]}
    snap.identify(one, "us.game-hololive-dreams.com")
    other = {"user": [{"public_user_id": "123456789"}]}
    snap.identify(other, "jp.game-hololive-dreams.com")
    assert "user" not in one and len(one["_account"]) == 16 and one["_account"] != other["_account"]
    assert "123456789" not in one["_account"]
    bare: dict = {"cards": []}
    snap.identify(bare, "us.game-hololive-dreams.com")
    assert "_account" not in bare


def test_a_failing_holowork_write_does_not_stop_the_refresh(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(snap, "DUMPS", tmp_path / "missing" / "\0bad")
    snap.write_holowork_state(_offer_read(GREEN, ROLL, ACCT), "main")
    assert "holowork  : not written" in capsys.readouterr().out


def test_decode_writes_the_collections_pages_rely_on_even_when_empty():
    """An account with no achievements, boards or slots gets empty lists, so a reader can tell
    "none" from a snapshot that never read them (a field the schema lacks stays absent)."""
    by_name = {v: k for k, v in snap.load_userdata_schema().items()}
    inner = b"".join(
        _bytes_field(by_name[name], _bytes_field(2, value))
        for name, value in (
            ("user_card_list", b"card-00001-3-nrml-0000-00"),
            ("user_character_list", b"chr-00001"),
            ("user", b"123456789"),
        )
    )
    decoded = snap.decode_snapshot(_bytes_field(1, inner))
    assert decoded.get("missions") == [] and decoded.get("boards") == []
    assert decoded["work_slots"] == [] and decoded["facilities"] == []
    assert decoded["user"] == [{"public_user_id": "123456789"}]
    assert "posters" not in decoded
    assert set(snap.ALWAYS_LISTED) <= {key for key, _names in snap.WANT.values()}


def test_card_parameters_name_the_account_they_were_read_from(monkeypatch, tmp_path):
    """Each row of `card_params.json` carries the snapshot's account (`refresh_card_params`), so
    the Holowork page can refuse another account's parameters; a read without one names none."""
    info = _bytes_field(1, b"card-00001-3-nrml-0000-00") + _varint_field(2, 600) + _varint_field(3, 200)
    info += _varint_field(4, 200) + _varint_field(5, 200)
    body = snap.frame(_bytes_field(1, info))
    monkeypatch.setattr(snap, "DUMPS", tmp_path)
    monkeypatch.setattr(snap, "call", lambda *a, **kw: ({}, {"grpc-status": "0"}, body))
    monkeypatch.setattr(snap, "unseal", lambda msg: msg)
    snap.refresh_card_params("host", "token", None, "mv", account=ACCT)
    rows = json.loads((tmp_path / "card_params.json").read_text("utf8"))
    assert [(r["id"], r["total"], r["account"]) for r in rows] == [("card-00001-3-nrml-0000-00", 600, ACCT)]
    snap.refresh_card_params("host", "token", None, "mv")
    assert "account" not in json.loads((tmp_path / "card_params.json").read_text("utf8"))[0]
