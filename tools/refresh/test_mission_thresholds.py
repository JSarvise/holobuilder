"""`account_snapshot.sub` keeps a mission's received thresholds as integers.

`UserMission.reward_received_thresholds` is a packed repeated int64: one length-delimited
value holding a run of varints. Decoded as text it broke on any value of 128 or more, so the
snapshot lost which tiers of the large achievements were claimed. Synthetic messages only.
"""

from __future__ import annotations

import account_snapshot as acc


def _key(fn: int, wt: int) -> bytes:
    return acc.write_varint(fn << 3 | wt)


def _string(fn: int, s: bytes) -> bytes:
    return _key(fn, 2) + acc.write_varint(len(s)) + s


def _mission(mission_id: str, progress: int, thresholds: list[int], packed: bool = True) -> bytes:
    body = _string(2, mission_id.encode()) + _key(4, 0) + acc.write_varint(progress)
    if packed:
        body += _string(5, b"".join(acc.write_varint(t) for t in thresholds))
    else:
        body += b"".join(_key(5, 0) + acc.write_varint(t) for t in thresholds)
    return body


def test_packed_thresholds_become_integers_at_any_size():
    thresholds = [10, 127, 128, 300, 100000, 2000000]
    row = acc.sub(_mission("mission-achievement-chr-00001-x", 2_000_000, thresholds), acc.MISSION)
    assert row["reward_received_thresholds"] == thresholds
    assert row["mission_id"] == "mission-achievement-chr-00001-x"
    assert row["progress"] == 2_000_000


def test_unpacked_thresholds_and_a_single_one_are_lists_too():
    row = acc.sub(_mission("m", 3, [1, 2, 3], packed=False), acc.MISSION)
    assert row["reward_received_thresholds"] == [1, 2, 3]
    row = acc.sub(_mission("m", 200, [200]), acc.MISSION)
    assert row["reward_received_thresholds"] == [200]


def test_a_mission_with_nothing_received_has_no_thresholds_field():
    row = acc.sub(_string(2, b"m") + _key(4, 0) + acc.write_varint(0), acc.MISSION)
    assert "reward_received_thresholds" not in row


def test_other_string_fields_are_still_text():
    row = acc.sub(_string(2, b"chr-00001") + _string(3, b"cos-1"), acc.CHAR)
    assert row == {"character_id": "chr-00001", "costume_id": "cos-1"}
