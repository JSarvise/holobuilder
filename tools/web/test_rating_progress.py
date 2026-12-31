"""The Holomem Rating page's progress card (`opt-rating.js`, `progressOf`): what each `progress`
event of a rating search shows. A team per song: the songs of one difficulty go through the
server in one batch, so the card names each song as its teams are searched, then counts the
batch of board plans on a step of its own, and stays there while the answers are put together.
The page's own function is run in Node; without Node it cannot be run and the test says so."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent / "static"
RUN = r"""
const fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const body = src.match(/^export function progressOf\([\s\S]*?^\}/m)[0].replace('export ', '');
const progressOf = vm.runInNewContext('(' + body + ')', {});
const [S, events, songs, steps] = JSON.parse(process.argv[2]);
const order = new Map(songs.map((id, i) => [id, i]));
console.log(JSON.stringify(events.map(ev => progressOf(S, ev, order, songs.length, steps))));
"""


def _shown(mode: str, events: list, songs: list, steps: int) -> list[dict]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's progress function cannot be run here")
    out = subprocess.run(
        [node, "-e", RUN, str(STATIC / "opt-rating.js"), json.dumps([{"rmode": mode}, events, songs, steps])],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(out.stdout)


def _events() -> list[dict]:
    """A team per song on three songs, as `rating_mode.run_each_song` sends them."""
    songs = ["m1", "m2", "m3"]
    out = [
        {"type": "progress", "stage": "songs", "done": k, "total": 3, "song": s} for k, s in enumerate(songs)
    ]
    out += [
        {"type": "progress", "stage": "songs", "sub": "materials", "done": d, "total": 7} for d in (1, 4, 7)
    ]
    out += [
        {"type": "progress", "stage": "songs", "sub": "answers", "done": k, "total": 3, "song": s}
        for k, s in enumerate(songs)
    ]
    out.append({"type": "progress", "stage": "charts", "sub": "probes", "done": 0, "total": 2})
    out.append({"type": "progress", "stage": "charts", "done": 0, "total": 2, "song": "m2"})
    return out


def test_a_team_per_song_advances_song_by_song_and_then_counts_the_plans():
    """With the boards planned, the card has a step after the songs for the batch of plans: the
    songs are named one after another, the plans counted as they come back, and the
    step stays on while each song's answer is put together. Nothing goes back to the first song."""
    songs = ["m1", "m2", "m3"]
    shown = _shown("each", _events(), songs, len(songs) + 1)
    assert [s["active"] for s in shown[:9]] == [0, 1, 2, 3, 3, 3, 3, 3, 3]
    assert [s["detail"] for s in shown[:3]] == ["song 1 of 3", "song 2 of 3", "song 3 of 3"]
    # counted, but with no time left drawn from the count: its total grows as the batch runs
    assert shown[3:6] == [
        {"active": 3, "detail": "1 of 7 plans so far"},
        {"active": 3, "detail": "4 of 7 plans so far"},
        {"active": 3, "detail": "7 of 7 plans so far"},
    ]
    assert [s["detail"] for s in shown[6:9]] == [f"finishing song {k} of 3" for k in (1, 2, 3)]
    # the songs' other charts, after every song: their probes go in one batch, on the same
    # step; then the step is the song whose chart is settled
    assert shown[9] == {"active": 3, "detail": "trying Hard on 2 songs"}
    assert shown[10] == {"active": 1, "detail": "trying Hard: 1 of 2"}


def test_without_a_plans_step_the_batch_keeps_the_song_it_is_on():
    """Boards that are not planned have no step after the songs: an event of the batch names no
    step, so the card stays on the last song instead of going back to the first."""
    songs = ["m1", "m2", "m3"]
    shown = _shown("each", _events(), songs, len(songs))
    assert [s.get("active") for s in shown[:10]] == [0, 1, 2, None, None, None, None, None, None, None]
    assert shown[9] == {"detail": "trying Hard on 2 songs"}


def test_one_team_keeps_its_one_step():
    events = [
        {"type": "progress", "stage": "songs", "round": 2},
        {"type": "progress", "stage": "songs", "sub": "materials", "done": 3, "total": 9},
    ]
    assert _shown("one", events, ["m1", "m2"], 1) == [
        {"active": 0, "detail": "round 2"},
        {"active": 0, "detail": "planning within your materials", "done": 3, "total": 9},
    ]


KEPT = r"""
const fs = require('node:fs'), vm = require('node:vm');
const source = fs.readFileSync(process.argv[1], 'utf8').replace(/\r\n/g, '\n');
const load = source.match(/^try \{\n  const kept[\s\S]*?^\} catch.*$/m)[0];
const kept = JSON.parse(process.argv[2]).map(doc => {
  const S = { rmode: 'each', rsort: 'max' };
  vm.runInNewContext(load, { S, JSON, Object, storedOptions: o => o, localStorage: { getItem: () => JSON.stringify(doc) } });
  return [S.rmode, S.rsort];
});
console.log(JSON.stringify(kept));
"""


def test_a_number_of_songs_stored_by_an_earlier_version_changes_nothing():
    """The other options stored with it are taken, whatever it said."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's code cannot be run here")
    docs = [
        {"rmode": "one", "rsort": "avg", "rsongs": n, "rsongsauto": True} for n in ("3", "all", "auto", 7)
    ]
    docs.append({"rmode": "one", "rsort": "avg", "rsongs": "5"})
    out = subprocess.run(
        [node, "-e", KEPT, str(STATIC / "opt-app.js"), json.dumps(docs)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    assert json.loads(out.stdout) == [["one", "avg"]] * len(docs)
    for file in ("opt-app.js", "opt-rating.js", "optimizer.html"):
        assert "rsongs" not in (STATIC / file).read_text("utf-8"), file
