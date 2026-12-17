"""The Optimizer's secondary targets dialog (`static/opt-targets.js`) run in Node with a stand-in
document: its "Holowork nodes" button marks the shown holomem's Holowork nodes at once (Keep only
where owned, Buy if possible where not when a click buys), and the chips name them. Without Node
the script cannot be run and the test says so."""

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
const make = tag => ({ tag, attrs: {}, children: [], listeners: {}, innerHTML: '', value: '',
  setAttribute(k, v) { this.attrs[k] = v; }, append(c) { this.children.push(c); },
  replaceChildren(...c) { this.children = c; }, addEventListener(t, f) { this.listeners[t] = f; },
  querySelector: () => null, querySelectorAll: () => [], showModal() { this.open = true; } });
const ids = new Map();
const byId = id => { if (!ids.has(id)) ids.set(id, make('#' + id)); return ids.get(id); };
const toasts = [];
const board = { nodes: { 'Y-010': { work: 'cube' }, 'Y-013': { work: 'cube' }, 'Y-008': { work: 'lesson' }, 'Y-001': {} },
  characters: { 'chr-1': { nodes: ['Y-010', 'Y-001'], slots: {} } } };
const doc = { characters: [{ chr: 'chr-1', name: 'One', sockets: [], nodes: [
  { id: 'Y-010', branch: 'Y', pos: [0, 0], state: 'owned' }, { id: 'Y-013', branch: 'Y', pos: [1, 0], state: 'none' },
  { id: 'Y-008', branch: 'Y', pos: [2, 0], state: 'none' }, { id: 'Y-001', branch: 'Y', pos: [3, 0], state: 'owned' },
  { id: 'B-001', branch: 'B', pos: [0, 1], state: 'owned' }] }] };
const hue = { hue: '#fff', g1: '#fff', g2: '#fff' };
const ctx = { document: { createElementNS: (_ns, t) => make(t), activeElement: null, getElementById: byId },
  console, JSON, Object, Math, Set, Map, String, Promise,
  byId, esc: String, fmt: String, toast: m => toasts.push(m), getJSON: async () => board, postJSON: async () => doc,
  chrOf: id => 'chr-' + String(id).split('-')[1], BRANCH: { G: hue, B: hue, R: hue, Y: hue }, effectText: () => '' };
vm.runInNewContext(src, ctx);
const S = { branches: 'GBRY', targets: [{ chr: 'chr-9', node: 'B-001', mode: 'buy' }] };
let changes = 0;
ctx.initTargets(S, [{ id: 'card-00001-4-x', owned: true, member: 'One' }], () => changes++);
const tick = () => new Promise(r => setImmediate(r));
const mode = v => byId('tgbmode').listeners.click({ target: { closest: () => ({ dataset: { v } }) } });
(async () => {
  await tick(); await tick();
  const out = {};
  byId('tgopen').onclick(); await tick();
  byId('tgbchr').onchange({ target: { value: 'chr-1' } }); await tick(); await tick(); await tick();
  byId('tgbwork').onclick();
  out.buy = S.targets.map(t => [t.chr, t.node, t.mode]);
  out.chips = byId('tglist').innerHTML;
  mode('keep'); byId('tgbwork').onclick();
  out.keep = S.targets.map(t => [t.chr, t.node, t.mode]);
  S.branches = 'GBR'; byId('tgbwork').onclick();
  out.toasts = toasts;
  byId('tgboard').listeners.close();
  out.changes = changes;
  console.log(JSON.stringify(out));
})();
"""


def test_the_holowork_nodes_button_marks_them_and_the_chips_name_them():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's script cannot be run here")
    out = subprocess.run(
        [node, "-e", RUN, str(STATIC / "opt-targets.js")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    got = json.loads(out.stdout)
    mine = ["chr-9", "B-001", "buy"]
    assert got["buy"] == [
        mine,
        ["chr-1", "Y-010", "keep"],
        ["chr-1", "Y-013", "buy"],
        ["chr-1", "Y-008", "buy"],
    ]
    assert (
        "Y-010 · Holowork cube · keep only" in got["chips"]
        and "Y-008 · Holowork Lesson Pt · buy" in got["chips"]
    )
    assert "B-001 · buy" in got["chips"] and 'class="o-chip hw"' in got["chips"]
    # with Keep only, the missing ones are no longer asked for
    assert got["keep"] == [mine, ["chr-1", "Y-010", "keep"]]
    # with the yellow branch switched off nothing can change there
    assert got["toasts"] == ["No Holowork node on this board can be changed."]
    assert got["changes"] == 1


def test_the_optimizer_takes_targets_another_page_stored():
    src = (STATIC / "opt-app.js").read_text("utf8")
    assert 'globalThis.addEventListener?.("storage"' in src and 'changed("targets")' in src
