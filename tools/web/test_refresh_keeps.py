"""A refresh that reads the same account leaves what was worked out standing: the plans held, the
planner's account tables and the engines are vouched for by what their files SAY
(`hbuilder.content_stamp`), and of the wallet and the snapshot by the part a plan reads. Each
thing a plan or an engine reads moves its key; what none reads does not.
"""

from __future__ import annotations

import json
import os
import time

import materials_plan
import ondemand
import pytest
import search_steps

from hbuilder import content_stamp, paths

RED_CUBE = "item-skill_tree_leader-1"
INVENTORY = {
    "_source": "live User/Get",
    "_captured_at": "2026-11-26T04:05:14+0100",
    "skill_tree": {"Red Cube": 3000},
    "items": {RED_CUBE: 3000, "item-card_level_up": 9767506},
}
SNAPSHOT = {
    "_bytes": 1403438,
    "missions": [{"id": "mission-1", "progress": 3}],
    "board_points": [{"point_id": "skill_tree_point-chr-00001", "quantity": 81}],
}


_LATEST = [0]


def _later(path) -> None:
    """The file as a later write leaves it: its time moves even where its bytes do not.

    The time given is past every one given before: two writes within a millisecond can carry
    the same time on the disk, and a second later they would still read as one."""
    st = path.stat()
    _LATEST[0] = max(st.st_mtime_ns + 1_000_000_000, _LATEST[0] + 1_000_000)
    os.utime(path, ns=(st.st_atime_ns, _LATEST[0]))


def _write(path, doc) -> None:
    path.write_text(json.dumps(doc), encoding="utf-8")
    _later(path)


# ------------------------------------------------------------------------- the digests
def test_a_file_written_again_with_the_same_bytes_keeps_its_digest(tmp_path):
    path = tmp_path / "board_state.json"
    path.write_text('{"chr-00001": {"nodes": ["R-001"]}}', encoding="utf-8")
    first = content_stamp.of_file(path)
    path.write_text('{"chr-00001": {"nodes": ["R-001"]}}', encoding="utf-8")
    _later(path)
    assert content_stamp.of_file(path) == first
    path.write_text('{"chr-00001": {"nodes": ["R-002"]}}', encoding="utf-8")
    _later(path)
    assert content_stamp.of_file(path) != first


def test_a_file_of_the_same_size_written_at_a_later_time_is_read_again(tmp_path):
    path = tmp_path / "inventory.json"
    _write(path, {"items": {RED_CUBE: 10}})
    first = content_stamp.of_file(path)
    _write(path, {"items": {RED_CUBE: 11}})
    assert content_stamp.of_file(path) != first


def test_a_file_written_twice_within_the_clocks_step_is_read_again(tmp_path):
    path = tmp_path / "inventory.json"
    at = path.parent.stat().st_mtime_ns  # now: nothing has settled
    path.write_text('{"items": 10}', encoding="utf-8")
    os.utime(path, ns=(at, at))
    first = content_stamp.of_file(path)
    path.write_text('{"items": 11}', encoding="utf-8")
    os.utime(path, ns=(at, at))  # the same size, the same time
    assert content_stamp.of_file(path) != first


def test_a_file_written_while_it_was_read_is_read_again_the_next_time(tmp_path, monkeypatch):
    path = tmp_path / "board_state.json"
    path.write_text("as the refresh found it", encoding="utf-8")
    long_ago = path.stat().st_mtime_ns - 60 * 10**9
    os.utime(path, ns=(long_ago, long_ago))
    real = content_stamp.of_bytes

    def read_while_written(data):
        # a write comes in between the reading and the look at the file after it
        os.utime(path, ns=(long_ago + 10**9, long_ago + 10**9))
        return real(data)

    monkeypatch.setattr(content_stamp, "of_bytes", read_while_written)
    half = content_stamp.of_file(path)
    monkeypatch.setattr(content_stamp, "of_bytes", real)
    # even with the size and the time it had before the reading: what was read then is not
    # taken for the file's
    path.write_text("as the refresh left it!", encoding="utf-8")
    os.utime(path, ns=(long_ago, long_ago))
    whole = content_stamp.of_file(path)
    assert whole != half and whole == real(b"as the refresh left it!")


def test_a_settled_file_is_read_once(tmp_path, monkeypatch):
    path = tmp_path / "charts_all.json"
    path.write_text("{}", encoding="utf-8")
    long_ago = path.stat().st_mtime_ns - 60 * 10**9
    os.utime(path, ns=(long_ago, long_ago))
    first = content_stamp.of_file(path)
    reads: list = []
    real = content_stamp.of_bytes
    monkeypatch.setattr(content_stamp, "of_bytes", lambda data: reads.append(1) or real(data))
    assert content_stamp.of_file(path) == first and content_stamp.of_file(path) == first
    assert not reads


def _reads(monkeypatch) -> list:
    reads: list = []
    real = content_stamp.of_bytes
    monkeypatch.setattr(content_stamp, "of_bytes", lambda data: reads.append(1) or real(data))
    return reads


def test_a_settled_file_is_read_once_whatever_day_the_process_takes_it_to_be(tmp_path, monkeypatch):
    path = tmp_path / "charts_all.json"
    path.write_text("{}", encoding="utf-8")
    long_ago = path.stat().st_mtime_ns - 60 * 10**9
    os.utime(path, ns=(long_ago, long_ago))
    # a process on a clock of its own, a month before the files were written
    monkeypatch.setattr(time, "time_ns", lambda: long_ago - 30 * 86400 * 10**9)
    monkeypatch.setattr(time, "time", lambda: long_ago / 1e9 - 30 * 86400)
    reads = _reads(monkeypatch)
    first = content_stamp.of_file(path)
    assert content_stamp.of_file(path) == first and content_stamp.of_file(path) == first
    assert len(reads) == 1


def test_a_file_dated_after_the_systems_clock_settles_once_it_has_stood_unwritten(tmp_path, monkeypatch):
    path = tmp_path / "skilltree.json"
    path.write_text("{}", encoding="utf-8")
    ahead = path.stat().st_mtime_ns + 3600 * 10**9
    os.utime(path, ns=(ahead, ahead))
    now = [100.0]
    monkeypatch.setattr(content_stamp, "_elapsed", lambda: now[0])
    reads = _reads(monkeypatch)
    first = content_stamp.of_file(path)
    now[0] += 1.0
    assert content_stamp.of_file(path) == first and len(reads) == 2  # not yet: read again
    now[0] += 1.5
    assert content_stamp.of_file(path) == first and len(reads) == 3  # read, and it has stood
    assert content_stamp.of_file(path) == first and len(reads) == 3
    path.write_text("[]", encoding="utf-8")  # another size, another time
    assert content_stamp.of_file(path) != first


def test_a_missing_file_has_a_digest_of_its_own_and_is_read_once_it_is_there(tmp_path):
    path = tmp_path / "cards_next.json"
    assert content_stamp.of_file(path) == content_stamp.MISSING
    path.write_text("{}", encoding="utf-8")
    assert content_stamp.of_file(path) not in (content_stamp.MISSING, "")


def test_a_part_moves_with_what_its_reader_takes_and_with_nothing_else(tmp_path):
    path = tmp_path / "doc.json"
    _write(path, {"read": {"b": 1, "a": 2}, "rest": 1})
    first = content_stamp.of_part(path, "read", lambda doc: doc["read"])
    _write(path, {"rest": 2, "read": {"a": 2, "b": 1}})  # the rest, and the order of the keys
    assert content_stamp.of_part(path, "read", lambda doc: doc["read"]) == first
    _write(path, {"read": {"a": 2, "b": 3}, "rest": 2})
    assert content_stamp.of_part(path, "read", lambda doc: doc["read"]) != first


def test_a_file_its_reader_cannot_take_is_digested_whole(tmp_path):
    path = tmp_path / "doc.json"
    path.write_text("not json", encoding="utf-8")
    first = content_stamp.of_part(path, "read", lambda doc: doc["read"])
    path.write_text("not json either", encoding="utf-8")
    second = content_stamp.of_part(path, "read", lambda doc: doc["read"])
    _write(path, ["a list has no part"])
    third = content_stamp.of_part(path, "read", lambda doc: doc["read"])
    assert len({first, second, third}) == 3 and first.startswith("whole:")


def test_two_parts_of_one_file_are_held_apart(tmp_path):
    path = tmp_path / "doc.json"
    _write(path, {"a": 1, "b": 2})
    assert content_stamp.of_part(path, "a", lambda doc: doc["a"]) != content_stamp.of_part(
        path, "b", lambda doc: doc["b"]
    )


# ------------------------------------------------------------------------- what a plan reads
def test_the_wallet_part_is_what_the_balance_is_read_from(tmp_path):
    import tree_optimise as to

    assert to.wallet_part(INVENTORY) == {RED_CUBE: 3000}
    doc = {"items": {cur: 5 for cur in to.CURRENCIES}, "skill_tree": {"Red Cube": 1}}
    _write(tmp_path / "inventory.json", doc)
    held, _source = to.balance_from_disk(tmp_path)
    assert held == to.wallet_part(doc)


def test_the_board_points_part_is_what_the_points_are_read_from(tmp_path, monkeypatch):
    import tree_optimise as to

    monkeypatch.setattr(to, "DUMPS", tmp_path)
    _write(tmp_path / "account_snapshot_main.json", SNAPSHOT)
    assert to.board_points_part(SNAPSHOT) == SNAPSHOT["board_points"]
    assert to._character_points() == {"chr-00001": 81}


@pytest.fixture
def account(tmp_path, monkeypatch):
    """A folder with every file a plan is made from, and the two stamps reading it."""
    import board_plan_solver as bps
    import test_materials_plan as plans

    dumps = tmp_path / "tools/recon/proxy/dumps"
    monkeypatch.setattr(paths, "REPO", tmp_path)
    monkeypatch.setattr(paths, "STATE", tmp_path / "state")
    monkeypatch.setattr(materials_plan, "DUMPS", dumps)
    monkeypatch.setattr(ondemand, "DUMPS", dumps)
    monkeypatch.setattr(ondemand.leaf_inputs, "today_keys", lambda basis, difficulty: ({}, "scoring-key"))
    monkeypatch.setattr(ondemand.leaf_inputs, "every_chart_digest", lambda: "charts")
    listed = {f"tools/recon/proxy/dumps/{name}" for name in materials_plan._PLAN_INPUTS}
    files = sorted({*plans.ACCOUNT_FILES, *bps._STAMPED, *listed})
    for rel in files:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text('{"as": "captured"}', encoding="utf-8")
    _write(dumps / "inventory.json", INVENTORY)
    _write(dumps / "account_snapshot_main.json", SNAPSHOT)
    return tmp_path, dumps, files


def _keys() -> tuple:
    return materials_plan._plan_stamp(), ondemand.account_key("EXPERT")


def test_a_refresh_of_the_same_account_moves_no_key(account):
    root, dumps, files = account
    plan, engine = _keys()
    for rel in files:  # every file written again as it was, at a later time
        (root / rel).write_bytes((root / rel).read_bytes())
        _later(root / rel)
    # the capture's time, an item no board costs, the page's copy of the wallet
    doc = json.loads(json.dumps(INVENTORY))
    doc["_captured_at"] = "2026-11-27T09:00:00+0100"
    doc["items"]["item-card_level_up"] += 1234
    doc["skill_tree"]["Red Cube"] = 1
    _write(dumps / "inventory.json", doc)
    # the snapshot's missions and size
    doc = json.loads(json.dumps(SNAPSHOT))
    doc["missions"][0]["progress"] = 4
    doc["_bytes"] += 9
    _write(dumps / "account_snapshot_main.json", doc)
    assert _keys() == (plan, engine)


def test_a_material_spent_moves_the_plans_and_the_engine(account):
    _root, dumps, _files = account
    plan, engine = _keys()
    doc = json.loads(json.dumps(INVENTORY))
    doc["items"][RED_CUBE] -= 1
    _write(dumps / "inventory.json", doc)
    now = _keys()
    assert now[0] != plan and now[1] != engine


def test_a_board_point_earned_moves_the_plans_and_the_engine(account):
    _root, dumps, _files = account
    plan, engine = _keys()
    doc = json.loads(json.dumps(SNAPSHOT))
    doc["board_points"][0]["quantity"] += 1
    _write(dumps / "account_snapshot_main.json", doc)
    now = _keys()
    assert now[0] != plan and now[1] != engine


def test_every_file_a_plan_reads_moves_the_plans_and_the_engine_when_it_says_something_else(account):
    root, _dumps, files = account
    other = {
        "inventory.json": {"items": {RED_CUBE: 1}},
        "account_snapshot_main.json": {"board_points": []},
    }
    before = _keys()
    for rel in files:
        _write(root / rel, other.get(os.path.basename(rel), {"as": "read again"}))
        now = _keys()
        assert now[0] != before[0], f"{rel} does not move the plan's stamp"
        assert now[1] != before[1], f"{rel} does not move the engine's key"
        before = now


def test_the_stamp_is_the_same_in_another_process_of_the_same_files(account):
    """A plan crosses to a worker and back with its stamp: the two processes compare them."""
    before = materials_plan._plan_stamp()
    content_stamp._HELD.clear()  # a process that has read nothing yet
    assert materials_plan._plan_stamp() == before
    assert all(isinstance(part, str) for part in before)


# ------------------------------------------------------------------------- the plans held
def test_a_plan_held_outlives_a_refresh_of_the_same_account_and_not_one_of_another(account, monkeypatch):
    import test_materials_plan as plans

    _root, dumps, _files = account
    monkeypatch.setattr(materials_plan, "_PLANS", {})
    solved = plans._counting_solver(monkeypatch)
    ask = ("card-00001-5-a-0000-00", ["card-00002-5-b-0000-00"], "m0020", {"objective": "expected"})
    first = materials_plan.plan_for(*ask)
    doc = json.loads(json.dumps(INVENTORY))
    doc["_captured_at"] = "2026-11-27T09:00:00+0100"
    _write(dumps / "inventory.json", doc)
    assert materials_plan.plan_for(*ask) is first and len(solved) == 1
    doc["items"][RED_CUBE] -= 100
    _write(dumps / "inventory.json", doc)
    assert materials_plan.plan_for(*ask) is not first and len(solved) == 2


def test_a_plan_a_worker_made_from_another_account_is_not_held(account, monkeypatch):
    _root, dumps, _files = account
    monkeypatch.setattr(materials_plan, "_PLANS", {})
    ask = ("card-00001-5-a-0000-00", ["card-00002-5-b-0000-00"], "m0020", {"objective": "expected"})
    made = (materials_plan._plan_stamp(), "the plan", False)
    doc = json.loads(json.dumps(SNAPSHOT))
    doc["board_points"][0]["quantity"] = 0
    _write(dumps / "account_snapshot_main.json", doc)
    materials_plan.remember(*ask, made)
    assert materials_plan.held_plan(*ask) is None
    materials_plan.remember(*ask, (materials_plan._plan_stamp(), "the plan", False))
    assert materials_plan.held_plan(*ask)[1] == "the plan"


# ------------------------------------------------------------------------- the engine held
def test_a_refresh_of_the_same_account_is_seen_though_it_moves_no_key(account):
    root, _dumps, files = account
    keys, written = _keys(), materials_plan.account_written()
    assert materials_plan.account_written() == written
    for rel in files:
        (root / rel).write_bytes((root / rel).read_bytes())
        _later(root / rel)
        now = materials_plan.account_written()
        assert now != written, f"{rel} written again goes unseen"
        written = now
    assert _keys() == keys


def test_an_engine_kept_across_a_refresh_forgets_what_its_searches_left_and_nothing_else():
    eng = ondemand.Engine.__new__(ondemand.Engine)
    eng.hints = {("m0342",): [("leader", ("a", "b"))]}
    eng.served = search_steps.ServedTeams()
    ask = "account", "score", "m0342"
    eng.served.hold(ask, "EXPERT", "", [("leader", ("a", "b"))])
    eng.boards_held = {("team",): (True, 1.0, 2.0)}
    eng._setups = {"key": "setup"}
    eng.written = None
    eng.refreshed(("as first found",))  # the first search: nothing to compare with
    eng.refreshed(("as first found",))  # the next one, no refresh between them
    assert eng.hints and eng.served.beside(ask, "EXPERT", "")
    eng.refreshed(("written again",))
    assert eng.hints == {} and eng.served.beside(ask, "EXPERT", "") == []
    assert eng.boards_held == {("team",): (True, 1.0, 2.0)} and eng._setups == {"key": "setup"}
    eng.hints[("m0342",)] = [("leader", ("a", "b"))]
    eng.refreshed(("written again",))
    assert eng.hints  # what the searches after that refresh leave is theirs


def test_every_search_on_the_account_tells_its_engine_how_it_finds_the_files(account, monkeypatch):
    root, dumps, _files = account
    seen: list = []

    class Held:
        closed = False
        key = "key"

        def __init__(self, *a, **k):
            pass

        def refreshed(self, written):
            seen.append(written)

        def acquire(self):
            return self

        def close(self):
            self.closed = True

    class Levers:
        def engine_key(self):
            return "levers"

    monkeypatch.setattr(ondemand, "Engine", Held)
    monkeypatch.setattr(ondemand, "_ENGINES", {})
    first = ondemand.engine("account", "EXPERT", assumptions=Levers(), current_key=lambda: "key")
    assert ondemand.engine("account", "EXPERT", assumptions=Levers(), current_key=lambda: "key") is first
    assert len(seen) == 2 and seen[0] == seen[1] == materials_plan.account_written()
    doc = json.loads(json.dumps(INVENTORY))
    doc["_captured_at"] = "2026-11-27T09:00:00+0100"
    _write(dumps / "inventory.json", doc)
    assert ondemand.engine("account", "EXPERT", assumptions=Levers(), current_key=lambda: "key") is first
    assert seen[2] != seen[1]
    # a maxed engine reads no file of the account: a refresh never rebuilt it
    ondemand.engine("maxed", "EXPERT", current_key=lambda: "key")
    assert len(seen) == 3
