"""A share of runs as the pages write it (`chance`, in `opt-util.js` and its copy in `vs-util.js`):
what can happen never reads 0 %, and what can fail never reads 100 %."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent / "static"
RUN = r"""
const fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync(process.argv[1], 'utf8').replace(/\r\n/g, '\n');
const dec = src.match(/^export const dec = .*$/m)[0].replace('export ', '');
const chance = src.match(/^export const chance = [\s\S]*?^\};/m)[0].replace('export ', '');
const run = vm.runInNewContext(dec + chance + ' chance');
console.log(JSON.stringify(JSON.parse(process.argv[2]).map(a => run(...a))));
"""
CASES = [
    ([0.085465], "8.55%"),
    ([0.0965709], "9.66%"),
    ([0], "0%"),
    ([1e-13], "under 0.01%"),
    ([0.00004], "under 0.01%"),
    ([0.0001], "0.01%"),
    ([0.99999], "over 99.99%"),
    ([1], "100%"),
    ([0.0004, 1], "under 0.1%"),
    ([0.4931, 1], "49.3%"),
]


@pytest.mark.parametrize("page", ["opt-util.js", "vs-util.js"])
def test_what_can_happen_never_reads_zero(page):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the pages' formatter cannot be run here")
    out = subprocess.run(
        [node, "-e", RUN, str(STATIC / page), json.dumps([args for args, _ in CASES])],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    assert json.loads(out.stdout) == [text for _, text in CASES]
