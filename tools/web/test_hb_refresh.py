"""The account refresh every Refresh button runs (`static/hb-refresh.js`), in Node with stand-in
requests: what each answer of POST /api/refresh means, the wait for a refresh already running
(GET /api/meta until `refresh_running` is off) and a request that never reached the server.
Without Node the module cannot be run and the test says so."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent / "static"

RUN = r"""
const fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync(process.argv[1], 'utf8').replace(/\r\n/g, '\n')
  .replace(/^import .*$/gm, '').replace(/^export /gm, '');
let post, metas, asked = [];
const ctx = {
  console, JSON, Boolean, Error, Promise,
  setTimeout: fn => setImmediate(fn),
  postJSON: async (url, body) => { asked.push(url); return post(); },
  getJSON: async url => { asked.push(url); const m = metas.shift(); if (m instanceof Error) throw m; return m; },
};
vm.runInNewContext(src + '\nthis.api = { runRefresh, waitRefresh, refreshRunning, isRefreshing };', ctx);
const { runRefresh, refreshRunning, isRefreshing } = ctx.api;
(async () => {
  const out = {};
  const run = async (answer, ...metaList) => {
    post = answer; metas = metaList; asked = [];
    const states = [], said = [];
    const r = await runRefresh(on => states.push([on, isRefreshing()]), t => said.push(t));
    return { r, states, said, asked };
  };
  out.full = await run(async () => ({ returncode: 0 }));
  out.maintenance = await run(async () => ({ returncode: 3 }));
  out.dateChanged = await run(async () => ({ returncode: 1, stdout: 'x DATE_CHANGED y' }));
  out.partial = await run(async () => ({ returncode: 2 }));
  out.noted = await run(async () => ({ returncode: 0, note: 'New cards: run refresh.cmd.' }));
  out.notedPartial = await run(async () => ({ returncode: 1, note: 'New cards: run refresh.cmd.' }));
  const busy = new Error('a refresh is already running; wait for it to finish');
  out.running = await run(async () => { throw busy; }, { refresh_running: true }, null, { refresh_running: false, owned: 7 });
  out.down = await run(async () => { throw new Error('The server is not answering.'); });
  metas = [{ refresh_running: true }]; out.runningNow = await refreshRunning();
  metas = [new Error('down')]; out.runningDown = await refreshRunning();
  console.log(JSON.stringify(out));
})();
"""


def _run() -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the module cannot be run here")
    out = subprocess.run(
        [node, "-e", RUN, str(STATIC / "hb-refresh.js")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(out.stdout)


def test_each_answer_of_the_refresh_says_what_happened_and_whether_to_read_the_account_again():
    got = _run()
    full = got["full"]
    assert full["r"] == {"ran": True, "ok": True, "text": "Refresh finished."}
    # the button is busy while it runs and free once it ends
    assert full["states"] == [[True, True], [False, False]] and full["asked"] == ["/api/refresh"]
    assert got["maintenance"]["r"]["ran"] and not got["maintenance"]["r"]["ok"]
    assert "in maintenance: nothing was refreshed" in got["maintenance"]["r"]["text"]
    assert "open hololive Dreams once" in got["dateChanged"]["r"]["text"]
    assert got["partial"]["r"] == {
        "ran": True,
        "ok": False,
        "text": "Refresh exited 2: partial (see the server log).",
    }


def test_the_servers_note_follows_what_happened():
    got, note = _run(), "New cards: run refresh.cmd."
    assert got["noted"]["r"] == {"ran": True, "ok": True, "text": f"Refresh finished. {note}", "note": note}
    assert got["notedPartial"]["r"]["text"] == f"Refresh exited 1: partial (see the server log). {note}"


def test_a_refresh_already_running_is_waited_for_until_the_server_says_it_ended():
    got = _run()
    running = got["running"]
    assert running["said"] == ["a refresh is already running; wait for it to finish"]
    # one POST, refused; then /api/meta until refresh_running is off (an unreadable answer waits on)
    assert running["asked"] == ["/api/refresh", "/api/meta", "/api/meta", "/api/meta"]
    assert running["r"]["ran"] and running["r"]["ok"] and running["r"]["meta"]["owned"] == 7
    assert running["states"] == [[True, True], [False, False]]
    assert got["runningNow"] is True and got["runningDown"] is False


def test_a_request_that_never_reached_the_server_refreshed_nothing():
    down = _run()["down"]
    assert down["r"] == {"ran": False, "ok": False, "text": "Refresh failed: The server is not answering."}
    assert down["states"] == [[True, True], [False, False]]
