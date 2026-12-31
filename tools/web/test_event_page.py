"""The Event page's own code (`opt-event.js`), run in Node: the Multi Live calculator (`fillMulti`) and
the charts a Highlight pool is named with (`poolKeys`)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest


def test_highlight_controls_submit_the_selected_objective_to_the_event_job(monkeypatch):
    from types import SimpleNamespace

    from hbweb import config, event, jobs, search

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to run the optimizer page")
    web = Path(__file__).resolve().parent
    out = subprocess.run(
        [node, str(web / "test_highlight_controls.cjs"), str(web / "static")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    monkeypatch.setattr(config, "EVENT_BONUS_PATH", Path(__file__))
    monkeypatch.setattr(search, "contender_of", lambda *_args: None)
    launched, replies = [], []

    def launch(runner, opts, kind):
        assert runner is jobs.run_event_job and kind == "event"
        launched.append((opts["song"], opts["objective"], opts["multi"], opts["rank"], opts["pool_check"]))
        return SimpleNamespace(job_id="1")

    monkeypatch.setattr(jobs, "launch", launch)
    for body in json.loads(out.stdout):
        assert body["max_level"] == 30
        event.start_event_run(
            SimpleNamespace(
                read_json_body=lambda b=body: b, reply_json=lambda status, _: replies.append(status)
            )
        )
    # Sort by Max is kept on a Highlight pool: its search is ranked by Max too
    solo = ("highlight", "event_song", False, "max", True)
    multi = ("highlight", "event_song", True, "max", True)
    assert launched == [
        ("highlight", "event_song", False, "expected", True),
        multi,
        solo,
        solo,
        solo,
        ("highlight", "event_points", False, "expected", True),
        solo,
        ("m0342", "event_song", False, "max", False),
        solo,
        multi,
        ("highlight", "event_points", True, "expected", True),
    ]
    assert replies == [202] * len(launched)


RUN = r"""
const fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync(process.argv[1], 'utf8').split(String.fromCharCode(13)).join('');
const body = src.match(/^const ownOf = [\s\S]*?^async function fillMulti\([\s\S]*?^\}/m)[0];
const box = { textContent: '' }, waiting = [];
const page = vm.runInNewContext(`let shownC = null, multiScore = "15000000", ownScore = ""; ${body}
  ({ fillMulti, show: c => { shownC = c; } })`, {
  document: { querySelectorAll: sel => sel.includes('data-multi-out') ? [box] : [] },
  fmt: String, toast() {}, accountIs() {}, postJSON: (_url, body) => new Promise(done => waiting.push({ body, done })),
});
const S = { boosts: 3, holopass: false }, ctx = { D: {} };
const at = score => ({ ctx, S, res: { length_permil: 1000 }, rows: [{ score, live_permil: 0 }] });
const answer = async k => { waiting[k].done({ event_points: 'points of ' + waiting[k].body.score + ' at ' + waiting[k].body.boosts }); await new Promise(r => setTimeout(r, 0)); };
(async () => {
  const seen = [], expert = at(1), hard = at(2);
  page.show(expert); page.fillMulti(expert, expert.rows[0], 0);
  // Hard takes the page: its own points, whatever the Expert row still had on its way
  page.show(hard); page.fillMulti(hard, hard.rows[0], 0);
  page.fillMulti(expert, expert.rows[0], 0);   // the timer typed before the change
  seen.push(waiting.length);
  await answer(1); seen.push(box.textContent);
  await answer(0); seen.push(box.textContent);
  // the same row with another Live Boost: the answer for the old one comes last and is not shown
  page.fillMulti(hard, hard.rows[0], 0); S.boosts = 10; page.fillMulti(hard, hard.rows[0], 0);
  await answer(3); await answer(2); seen.push(box.textContent);
  console.log(JSON.stringify(seen));
})();
"""


def test_the_multi_calculator_never_writes_a_row_that_left_the_page_over_the_one_shown():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's code cannot be run here")
    page = Path(__file__).resolve().parent / "static" / "opt-event.js"
    out = subprocess.run(
        [node, "-e", RUN, str(page)], capture_output=True, text=True, encoding="utf-8", timeout=60, check=True
    )
    assert json.loads(out.stdout) == [2, "points of 2 at 3", "points of 2 at 3", "points of 2 at 10"]


def test_a_pool_song_is_named_with_the_chart_it_is_played_at():
    """A level cap puts a song on HARD and a row can play another at its other chart: both are named, so
    the detail, the export and the file's chart record are those charts'; a song on the request's is not."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's code cannot be run here")
    page = (Path(__file__).resolve().parent / "static" / "opt-event.js").read_text(encoding="utf-8")
    start = page.index("const poolChart = ")
    code = page[start : page.index("function poolHTML(")]
    pool = [
        {"music_id": "m0001", "difficulty": "HARD", "level": 18},
        {"music_id": "m0034", "difficulty": "EXPERT", "level": 26},
        {
            "music_id": "m0408",
            "difficulty": "EXPERT",
            "level": 26,
            "others": [{"difficulty": "HARD", "level": 18}, {"difficulty": "EASY", "level": 7}],
        },
    ]
    ask = f"""{code}; const pool = {json.dumps(pool)}, at = d => ({{pool_charts: {{m0408: d}}}});
      console.log(JSON.stringify([poolKeys(pool, at("HARD"), "EXPERT"), ...["HARD", "EASY"].map(d => poolChart(pool[2], at(d)).level)]))"""
    out = subprocess.run(
        [node, "-e", ask], capture_output=True, text=True, encoding="utf-8", timeout=60, check=True
    )
    # and at the level of the chart played, whichever of its others that is
    assert json.loads(out.stdout) == [["m0001/HARD", "m0034", "m0408/HARD"], 18, 7]


def test_listed_cards_carry_their_own_name():
    """`/api/event` and `/api/event/past` give each listed card the catalogue's `title` (the
    card's own name, which names a team member); a dict that is not a card is left alone."""
    from hbweb.event import with_card_titles

    payload = {
        "live": {"cards": [{"id": "card-00031-5-uniq-0105-00", "costume_name": "Outdoor Vibe"}]},
        "music": [{"music_id": "m1", "card": {"id": "card-99999-5-none-0000-00", "costume_name": "X"}}],
        "owned_bonus_cards": [],
        "meta": {"id": "card-00031-5-uniq-0105-00"},
    }
    out = with_card_titles(payload)
    assert out["live"]["cards"][0]["title"] == "Vibrant Shower of Fallen Gold"
    assert out["music"][0]["card"]["title"] is None
    assert "title" not in out["meta"]
