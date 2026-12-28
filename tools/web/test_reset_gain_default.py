"""The pages' Minimum gain per reset: none unless the player asks for one, stored options included."""

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

STATIC = Path(__file__).resolve().parent / "static"

RUN = r"""
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
const [util, stored] = process.argv.slice(1);
const source = readFileSync(util, 'utf8'), from = source.indexOf('export const RESET_GAIN');
const piece = source.slice(from, source.indexOf('\n}', from) + 2).replace(/^export /gm, '');
const { RESET_GAIN, storedOptions } = vm.runInNewContext(piece + '\n({ RESET_GAIN, storedOptions })');
const visit = o => ({ ...RESET_GAIN, ...storedOptions(o) });
console.log(JSON.stringify(JSON.parse(stored).map(visit)));
"""


def visits(*stored: Any) -> list[dict[str, Any]]:
    """The options each stored state opens the page with."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's own module cannot be run here")
    out = subprocess.run(
        [node, "--input-type=module", "-e", RUN, str(STATIC / "opt-util.js"), json.dumps(stored)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(out.stdout)


def test_a_reset_needs_no_gain_until_the_player_asks_for_one():
    assert [o["resetgain"] for o in visits({}, None, {"targets": []})] == ["0", "0", "0"]


def test_the_former_default_kept_in_a_browser_becomes_todays_once():
    first = visits({"resetgain": "0.01", "top": 5})[0]
    assert first == {"resetgain": "0", "resetsfree": True, "top": 5}
    # chosen since, it stays
    assert visits({**first, "resetgain": "0.01"})[0]["resetgain"] == "0.01"


@pytest.mark.parametrize("gain", ["0", "0.05", "0.2"])
def test_any_other_stored_gain_was_chosen_and_stays(gain):
    assert visits({"resetgain": gain})[0]["resetgain"] == gain


def test_both_pages_start_from_the_one_default_and_the_sheet_offers_it():
    for name in ("opt-app.js", "cl-search.js"):
        source = (STATIC / name).read_text("utf-8")
        assert "...RESET_GAIN" in source and "storedOptions(" in source
        assert not re.search(r'resetgain: "', source)
    sheet = (STATIC / "optimizer.html").read_text("utf-8")
    options = re.search(r'<select id="resetgain".*?</select>', sheet, re.S)
    assert options and re.findall(r'value="([^"]+)"', options[0]) == ["0", "0.01", "0.05", "0.2"]
