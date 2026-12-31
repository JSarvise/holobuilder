"""The line about a song's other chart once its check ends: which chart is ahead, by how much, on which
figure, and whether the other chart was searched or only the #1 team was scored there. The
pages' own functions are run in Node; without Node they cannot be run and the test says so."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent / "static"
PRELUDE = r"""
const fs = require('node:fs'), vm = require('node:vm');
const read = name => fs.readFileSync(process.argv[1] + '/' + name, 'utf8');
const util = read('opt-util.js'), score = read('opt-score.js'), event = read('opt-event.js');
const take = (src, names) => names.map(name => {
  const m = src.match(new RegExp('^(?:export )?(?:function ' + name + '\\([\\s\\S]*?^\\}|const ' + name + ' = (?:[^\\n]*;$|[\\s\\S]*?^\\};?))', 'm'));
  if (!m) throw new Error(name + ' is not in the page');
  return m[0].replace(/^export /, '');
}).join('\n');
const shared = take(util, ['sgn', 'gap']) + '\n' + take(score, ['titleCase', 'estimate', 'beatsBy', 'sameTeam', 'keptNote', 'chartNote', 'checkedOn']);
const base = () => ({ esc: String, dec: (n, d) => n.toFixed(d), calls: [] });
const text = html => html.replace(/<[^>]*>/g, '');
const out = v => console.log(JSON.stringify(v));
"""


def _node(script: str, *args: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's code cannot be run here")
    done = subprocess.run(
        [node, "-e", PRELUDE + script, str(STATIC), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(done.stdout)


def _check(gain, *, searched=True, probe=1.0, picked=("EXPERT", 26), other=("HARD", 18)):
    return {
        "state": "kept",
        "difficulty": picked[0],
        "level": picked[1],
        "other": other[0],
        "other_level": other[1],
        "probe": probe,
        "searched": searched,
        "gain": gain,
    }


def test_the_line_says_by_how_much_the_picked_chart_beats_the_other():
    lose = 1 / 1.042 - 1  # the picked chart gives 4.2 % more
    cases = [
        (_check(lose), "score"),
        (_check(lose, picked=("HARD", 18), other=("EXPERT", 26)), "Event Pt"),
        (_check(lose, searched=False), "Max"),
        (_check(1 / 1.0003 - 1), "MULTI SCORE contribution"),
        (_check(1 / 1.00001 - 1), "score"),
        (_check(None, searched=False), "score"),  # ahead, on figures that cannot be divided
        (_check(0.0), "score"),  # a tie
        (_check(0.0, searched=False), "score"),
        (_check(None), "score"),  # the other chart gave no team to compare
        (_check(None, searched=False, probe=None), "score"),  # the team could not be scored there
    ]
    script = r"""
const run = vm.runInNewContext(shared + '; chartNote', base());
out(JSON.parse(process.argv[2]).map(([c, what]) => run(c, c.difficulty, what)).map(text));
"""
    assert _node(script, json.dumps(cases)) == [
        "Expert 26 beats Hard 18 by 4.2% score",
        "Hard 18 beats Expert 26 by 4.2% Event Pt",
        "Expert 26 beats Hard 18 by 4.2% Max with this team",
        "Expert 26 beats Hard 18 by 0.03% MULTI SCORE contribution",
        "Expert 26 beats Hard 18 by under 0.01% score",
        "Expert 26 beats Hard 18 with this team",
        "",
        "",
        "",
        "",
    ]


def test_the_line_says_by_how_much_the_other_chart_beats_the_picked_one():
    """The same form, with the button that shows the other rows, whichever chart is shown."""
    hard = {"picked": ("EXPERT", 29), "other": ("HARD", 25)}
    back = {"picked": ("HARD", 20), "other": ("EXPERT", 27)}
    cases = [
        (_check(0.018, **hard), "HARD", "score"),
        (_check(0.004, **hard) | {"estimate": True}, "EXPERT", "score"),
        (_check(0.006, **back), "EXPERT", "Event Pt"),
        (_check(0.0003, **back) | {"estimate": True}, "HARD", "Max"),
        (_check(0.00001, **back), "HARD", "score"),
        (_check(0.02, searched=False, **hard), "EXPERT", "score"),
        (_check(None, **hard), "HARD", "score"),  # proved on other boards: nothing to state
        (_check(None, **hard), "EXPERT", "score"),
        (_check(1 / 1.01 - 1, **hard), "EXPERT", "Event Pt"),  # behind at the boosts chosen since
        (_check(0.0, **hard), "EXPERT", "Event Pt"),
    ]
    script = r"""
const run = vm.runInNewContext(shared + '; chartNote', base());
out(JSON.parse(process.argv[2]).map(([c, on, what]) => run({ ...c, state: 'found' }, on, what)).map(text));
"""
    assert _node(script, json.dumps(cases)) == [
        "Hard 25 beats Expert 29 by 1.8% score Show Expert 29",
        "Hard 25 beats Expert 29 by 0.4% score (estimate) Show Hard 25",
        "Expert 27 beats Hard 20 by 0.6% Event Pt Show Hard 20",
        "Expert 27 beats Hard 20 by 0.03% Max (estimate) Show Expert 27",
        "Expert 27 beats Hard 20 by under 0.01% score Show Expert 27",
        "Hard 25 beats Expert 29 by 2.0% score with this team Show Hard 25",
        "Showing Hard 25 Show Expert 29",
        "Hard 25 Show Hard 25",
        "Expert 29 beats Hard 25 by 1.0% Event Pt Show Hard 25",
        "Hard 25 Show Hard 25",
    ]


def test_the_score_page_keeps_the_line_and_brings_it_back():
    script = r"""
const c = { ...base(), document: {}, store: {}, setView() {}, paintChartNote() {}, rowsOf: () => [], swapChart() { c.calls.push('swap'); } };
c.stash = (_page, _ctx, v) => { c.store = JSON.parse(JSON.stringify(v)); };
c.unstash = () => c.store;
const page = vm.runInNewContext(shared + `; let cache, sel = 0, open, restored = false, chk = { url: 'search:k' };`
  + take(score, ['remember', 'restore', 'gotChart'])
  + `; ({ show: check => { cache = { url: 'search:k', check: { state: 'checking', other: 'HARD', other_level: 18 } }; gotChart({}, { check, payload: null }); return cache.check; },
         back: () => { cache = null; restore({ D: {} }); return cache.check; } })`, c);
const res = [];
for (const check of JSON.parse(process.argv[2])) {
  const now = page.show(check), then = page.back();
  res.push([now.state, text(vm.runInNewContext(shared + '; chartNote', base())(then, 'EXPERT', 'score'))]);
}
out(res);
"""
    sent = [
        {k: v for k, v in _check(g, searched=s).items() if k != "state"}
        for g, s in ((-0.2, True), (-0.2, False))
    ]
    sent.append({"other": "HARD", "error": "bad chart"})
    assert _node(script, json.dumps(sent)) == [
        ["kept", "Expert 26 beats Hard 18 by 25.0% score"],
        ["kept", "Expert 26 beats Hard 18 by 25.0% score with this team"],
        ["failed", "Couldn't check Hard 18."],
    ]


def test_the_event_page_reads_the_line_at_the_boosts_and_holopass_chosen_since():
    """The same check, painted at the options of the moment: as it arrives (they may have moved while
    it ran), after another change, and from what the page remembers."""
    script = r"""
const c = { ...base(), store: {}, stopEventCheck() { c.calls.push('stop'); }, paintChartNote() {}, optsKey: () => 'k', onChart: r => r, swapChart() { c.calls.push('swap'); } };
c.stash = (_page, _ctx, v) => { c.store = JSON.parse(JSON.stringify(v)); };
const page = vm.runInNewContext(shared + `; let live, sel = 0;`
  + take(event, ['remember', 'pointIndex', 'applyVerdict', 'gotChart'])
  + `; ({ got: (S, check) => { live = { key: 'k', res: { difficulty: 'EXPERT' }, check: { state: 'checking', other: 'HARD', other_level: 18 } }; gotChart({ S }, { check, payload: null }); return live; },
         at: (L, S) => { applyVerdict(L, S); return chartNote(L.check, L.res.difficulty, 'Event Pt'); } })`, c);
const check = JSON.parse(process.argv[2]);
const live = page.got({ boosts: 2, holopass: false }, check);
out([page.at(live, { boosts: 2, holopass: false }), page.at(live, { boosts: 10, holopass: true }),
  page.at(c.store, { boosts: 1, holopass: false })].map(text).concat(c.calls));
"""
    check = {k: v for k, v in _check(-0.5).items() if k != "state"}
    check["point_verdicts"] = [
        {"gain": 100 / (101 + k) - 1, "better": False, "wins": False, "estimate": False} for k in range(20)
    ]
    assert _node(script, json.dumps(check)) == [
        "Expert 26 beats Hard 18 by 3.0% Event Pt",
        "Expert 26 beats Hard 18 by 20.0% Event Pt",
        "Expert 26 beats Hard 18 by 1.0% Event Pt",
    ]
