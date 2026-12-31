"""A Challenge Live request reads the account's boards and holdings once (`row_detail.one_reading`), and
the next request sees what a refresh wrote in between."""

from __future__ import annotations

import json
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
import row_detail
import tower_options
import tower_paid
import tower_plan
import tower_teams
import tree_optimise as to
from hbweb import tower

WHOLE = {"chr-1": {"nodes": ["S-001", "R-001"]}}


@pytest.fixture
def account(tmp_path, monkeypatch):
    """The account's files with one wallet, and `(write, reads)`: another account over them, and how
    many times each was read."""
    reads = {"boards": 0, "wallet": 0, "points": 0}

    def write(gold: int, nodes: list[str]) -> None:
        (tmp_path / "board_state.json").write_text(json.dumps({"chr-1": {"nodes": nodes}}), "utf-8")
        (tmp_path / "inventory.json").write_text(json.dumps({"items": {"item-gold": gold}}), "utf-8")

    def counted(what, read):
        def call():
            reads[what] += 1
            return read()

        return call

    boards, gold = tmp_path / "board_state.json", tmp_path / "inventory.json"
    read_text = type(boards).read_text

    def text(path, *a, **kw):
        reads["boards"] += path == boards
        return read_text(path, *a, **kw)

    monkeypatch.setattr(type(boards), "read_text", text)
    monkeypatch.setattr(row_detail, "CAPTURED_BOARD", boards)
    monkeypatch.setattr(row_detail, "INVENTORY", gold)
    monkeypatch.setattr(row_detail, "_PRICES", {"R-001": {"points": 1, "cube": 5}})
    monkeypatch.setattr(to, "balance_from_disk", counted("wallet", lambda: ({"cube": 9}, "test")))
    monkeypatch.setattr(to, "_character_points", counted("points", lambda: {"chr-1": 4}))
    write(100, ["S-001"])
    return write, reads


def _bill() -> tuple:
    cost = row_detail._whole_plan_cost(WHOLE, SimpleNamespace(name_by_chr={}))
    assert cost["available"], cost
    return cost["hologold_wallet"], cost["buys"]


def _asked(run_job, *args) -> list:
    job = SimpleNamespace(events=queue.Queue(), cancel=threading.Event(), done=False)
    run_job(job, *args)
    events = list(job.events.queue)
    assert not [e for e in events if e["type"] == "error"], events
    return events


@pytest.mark.parametrize("page", ("stage", "route"))
def test_a_request_reads_the_account_once_and_the_next_one_again(account, monkeypatch, page):
    write, reads = account
    bills: list = []

    def search(*_a, **_kw):
        bills.append(_bill())
        write(50, ["S-001", "R-001"])  # a refresh while the request works: it goes on with its account
        bills.append(_bill())
        if page == "stage":
            return SimpleNamespace(payload=lambda: {"bill": _bill()})
        return {"routes": [{"steps": []}]}

    monkeypatch.setattr(tower_plan, "search", search)
    monkeypatch.setattr(tower_paid, "distinct_routes", list)
    monkeypatch.setattr(tower_plan, "shown", lambda opts: {})

    def ask():
        if page == "stage":
            events = _asked(tower._job, {}, "Search", {}, search, None)
            answer = events[-2]["payload"]["bill"]
        else:
            events = _asked(tower_plan.run_job, {})
            answer = events[-2]["payload"]["routes"][0]["left"]["hologold"], bills[-1][1]
        bills.append(answer)

    ask()
    assert bills == [(100, 1)] * 3 and reads == {"boards": 1, "wallet": 1, "points": 1}
    ask()
    assert bills[3:] == [(50, 0)] * 3 and reads == {"boards": 2, "wallet": 2, "points": 2}


def test_the_threads_of_a_request_have_its_account(account):
    """The search of the boards as they are goes in a thread of its own (`StageTeams.search`)."""
    write, reads = account
    bills: list = []

    def searched(executor):
        write(50, ["S-001", "R-001"])
        bills.append(executor.submit(_bill).result())

    stage = SimpleNamespace(
        search_with_current=searched, stop_current=threading.Event(), drain_current=lambda: None
    )
    with row_detail.one_reading():
        bills.append(_bill())
        tower_teams.StageTeams.search(stage)
        start = tower_options.account_now()
    assert bills == [(100, 1)] * 2 and reads == {"boards": 1, "wallet": 1, "points": 1}
    assert (start.hologold, start.boards) == (100, (("chr-1", frozenset({"S-001"}), ()),))


def test_threads_that_ask_at_once_read_once(account):
    _write, reads = account
    together = threading.Barrier(4)

    def ask():
        together.wait()
        return _bill()

    with (
        row_detail.one_reading(),
        ThreadPoolExecutor(max_workers=4, initializer=row_detail.share_reading()) as threads,
    ):
        bills = [f.result() for f in [threads.submit(ask) for _ in range(4)]]
    assert bills == [(100, 1)] * 4 and reads == {"boards": 1, "wallet": 1, "points": 1}


def test_an_account_never_captured_has_no_boards(account, monkeypatch, tmp_path):
    monkeypatch.setattr(row_detail, "CAPTURED_BOARD", tmp_path / "none.json")
    assert row_detail.boards_if_captured() == {}
    with pytest.raises(ValueError, match="not known"):
        tower_options.account_now()


def test_outside_a_request_each_bill_reads_the_account(account):
    write, reads = account
    assert _bill() == (100, 1)
    write(50, ["S-001", "R-001"])
    assert _bill() == (50, 0) and reads["points"] == 2


def test_a_holding_that_could_not_be_read_is_asked_for_again(account, monkeypatch):
    def broken():
        raise ValueError("half written")

    with row_detail.one_reading():
        with monkeypatch.context() as patch:
            patch.setattr(to, "_character_points", broken)
            assert row_detail._account_holdings()[3] is None
        assert row_detail._account_holdings()[3] == {"chr-1": 4}
