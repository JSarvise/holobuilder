"""The account check where the server and the pages apply it.

`test_account_moved.py` runs the check by itself and the pages on a stand-in for the server. These
go through the router's own dispatch, the routes the pages name an account on, the chart check's
event, an owned list that cannot be read, the answer a page keeps between visits and the notes on
screen."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from hbweb import about, config, jobs, router

HERE = Path(__file__).resolve().parent
REFUSED = (409, {"error": about.ACCOUNT_MOVED})


def _handler(asked: str | None) -> SimpleNamespace:
    sent: list = []
    return SimpleNamespace(
        headers={about.ACCOUNT_HEADER: asked} if asked else {},
        sent=sent,
        body_or_empty=dict,
        reply_json=lambda code, obj: sent.append((code, obj)),
    )


def test_the_router_serves_a_route_on_the_account_the_request_names(monkeypatch):
    monkeypatch.setattr(about, "account_stamp", lambda: "B")
    ran = []

    def route(h):
        ran.append(1)
        h.reply_json(200, {"ok": 1})

    for asked, sent in (("A", REFUSED), ("B", (200, {"ok": 1})), (None, (200, {"ok": 1}))):
        h = _handler(asked)
        assert router._dispatch(h, "/api/x", {"/api/x": route}, ()) is True
        assert h.sent == [sent]
    assert len(ran) == 2


def test_every_request_a_page_names_an_account_on_is_a_route_the_check_covers():
    # the check is on the routes matched whole (`_dispatch`), not on the ones matched by a prefix
    named = set()
    for path in (HERE / "static").glob("*.js"):
        named.update(re.findall(r'askOn\([^,()]+,\s*"(/api/[^"]+)"', path.read_text(encoding="utf-8")))
    assert {"/api/row-detail", "/api/board-doc", "/api/board-plan-account", "/api/export-team"} <= named
    whole = set(router.GET_ROUTES) | set(router.POST_ROUTES)
    assert named <= whole, sorted(named - whole)


def test_the_other_chart_s_check_says_the_account_it_ended_on(monkeypatch):
    monkeypatch.setattr(about, "account_stamp", lambda: "B")

    class Cancelled(Exception):
        pass

    done = jobs._chart_event({"other": "HARD"}, Cancelled, lambda: {"type": "chart", "check": {"wins": 1}})
    assert done == {"type": "chart", "check": {"wins": 1}, "account": "B"}


def test_an_owned_list_that_cannot_be_read_is_no_account_s(monkeypatch, tmp_path):
    for name in ("COLLECTION_PATH", "BOARD_STATE_PATH", "INVENTORY_PATH", "SNAPSHOT_PATH"):
        monkeypatch.setattr(config, name, tmp_path / "absent.json")
    owned = tmp_path / "owned.json"
    monkeypatch.setattr(config, "OWNED_PATH", owned)
    stamps = []
    for text in ('{"owned": []}', '{"owned": ["card-1"]}', '{"owned": ["card'):
        owned.write_text(text, encoding="utf-8")
        stamps.append(about.account_stamp())
    owned.unlink()
    stamps.append(about.account_stamp())
    # half written or missing, it is neither the account before nor an account without cards
    assert len(set(stamps[:3])) == 3 and stamps[3] not in stamps[:2]


PAGE = r"""
const kept = new Map(), notes = ['A', 'B'].map(of => ({ dataset: { account: of }, hidden: true }));
globalThis.document = { querySelectorAll: k => (k === '[data-account]' ? notes : []), getElementById: () => null };
globalThis.sessionStorage = { getItem: k => kept.get(k) ?? null, setItem: (k, v) => kept.set(k, v) };
globalThis.window = { addEventListener() {} };
const util = await import('./opt-util.js');
const ctx = { D: { meta: { answers_stamp: 's' } } }, got = {};
const shown = () => notes.filter(n => !n.hidden).map(n => n.dataset.account);
util.accountIs('A'); got.first = shown();
util.stash('score', ctx, { sel: 3 }, 'A');
got.same = util.unstash('score', ctx);
util.accountIs('B'); got.moved = util.unstash('score', ctx); got.notes = shown();
util.accountIs(undefined); got.unsaid = shown();
util.accountIs('A'); got.back = util.unstash('score', ctx);
util.stash('event', ctx, { sel: 1 });
util.accountIs('B'); got.unnamed = util.unstash('event', ctx);
console.log(JSON.stringify(got));
"""


def test_a_kept_answer_and_the_notes_on_screen_follow_the_account(tmp_path):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    for path in (HERE / "static").glob("*.js"):
        text = path.read_text(encoding="utf-8").replace('from "/', 'from "./')
        (tmp_path / path.name).write_text(text, encoding="utf-8")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "run.js").write_text(PAGE, encoding="utf-8")
    out = subprocess.run(
        ["node", str(tmp_path / "run.js")],
        capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
    )  # fmt: skip
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    # the answer comes back on its own account and on no other; one kept without an account, always
    assert got["same"] == {"sel": 3} == got["back"] and got["moved"] is None
    assert got["unnamed"] == {"sel": 1}
    # a note shows while its answer's account is not the one last read; no news leaves them as they are
    assert got["first"] == ["B"] and got["notes"] == ["A"] == got["unsaid"]
